"""Build worker.

Claims a queued job and walks it FETCHING to BUILDING to SCANNING to PUSHING. It stops
there. Handing a pushed digest to the runtime is the deploy worker's job in stage D, and
keeping the two apart is what stops the build host from needing runtime credentials.

Every failure lands the deployment in FAILED with a code an operator can triage from the
timeline alone, without SSH.
"""

from __future__ import annotations

import logging
import os
import socket
import tempfile
import time
import pathlib

from api import db
from api.services import apps as apps_svc
from api.services import deployments as svc
from api.state import State
from workers import queue
from workers.builder import build as builder
from workers.builder import github
from workers.builder import scan as scanner

log = logging.getLogger("builder")

POLL_SECONDS = float(os.environ.get("PAAS_BUILDER_POLL_SECONDS", "2"))
LEASE_SECONDS = int(os.environ.get("PAAS_BUILDER_LEASE_SECONDS", "1800"))


def worker_id() -> str:
    return f"builder-{socket.gethostname()}-{os.getpid()}"


def fail(deployment_id: str, code: str, message: str) -> None:
    with db.pool().connection() as conn:
        svc.advance(
            conn, deployment_id, State.FAILED, message[:500],
            failure_code=code, failure_message=message[:2000],
        )
    log.warning("deployment %s failed: %s", deployment_id, code)


def run_job(job: dict) -> None:
    deployment_id = str(job["id"])
    with db.pool().connection() as conn:
        app = apps_svc.get(conn, str(job["app_id"]))

    if not app["repo"]:
        fail(deployment_id, "NO_REPOSITORY",
             "this application has no repository yet; create one before deploying")
        return

    # FETCHING: a mutable ref becomes an immutable commit, recorded before any work.
    try:
        commit_sha = github.resolve_ref(app["repo"], job["requested_ref"])
    except github.SourceError as exc:
        fail(deployment_id, "FETCH_FAILED", str(exc))
        return

    with tempfile.TemporaryDirectory(prefix="paas-src-") as workdir:
        source = pathlib.Path(workdir) / "src"
        try:
            github.fetch_commit(app["repo"], commit_sha, source)
        except github.SourceError as exc:
            fail(deployment_id, "FETCH_FAILED", str(exc))
            return

        with db.pool().connection() as conn:
            svc.advance(conn, deployment_id, State.BUILDING,
                        f"building commit {commit_sha[:12]}", commit_sha=commit_sha)

        try:
            tag = builder.build(source, app["slug"], commit_sha)
        except builder.BuildError as exc:
            fail(deployment_id, "BUILD_FAILED", str(exc))
            return
        except Exception as exc:  # timeout, missing pack, killed process
            fail(deployment_id, "BUILD_ERROR", f"{type(exc).__name__}: {exc}")
            return

    # SCANNING: a blocking finding stops the release before it reaches the registry.
    with db.pool().connection() as conn:
        svc.advance(conn, deployment_id, State.SCANNING, "scanning image")
    try:
        result = scanner.scan(tag)
    except Exception as exc:
        fail(deployment_id, "SCAN_ERROR", f"{type(exc).__name__}: {exc}")
        return
    if result.blocked:
        fail(deployment_id, "SCAN_BLOCKED", result.summary())
        return

    # PUSHING: the digest is the artifact the runtime will run.
    with db.pool().connection() as conn:
        svc.advance(conn, deployment_id, State.PUSHING, f"pushing {tag}")
    try:
        digest = builder.push(tag)
    except builder.BuildError as exc:
        fail(deployment_id, "PUSH_FAILED", str(exc))
        return

    with db.pool().connection() as conn:
        conn.execute(
            "update deployments set image_digest = %s where id = %s", (digest, deployment_id)
        )
    log.info("deployment %s built %s", deployment_id, digest)


def tick() -> bool:
    """One poll. Returns True if a job was processed."""
    with db.pool().connection() as conn:
        queue.reap_stale(conn, LEASE_SECONDS)
        job = queue.claim(conn, worker_id(), kind="BUILD")
    if job is None:
        return False
    run_job(job)
    return True


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    scanner.require_scanner()  # fail fast rather than releasing unscanned images
    log.info("build worker %s started, polling every %ss", worker_id(), POLL_SECONDS)
    while True:
        try:
            if not tick():
                time.sleep(POLL_SECONDS)
        except KeyboardInterrupt:
            log.info("stopping")
            return
        except Exception:
            log.exception("worker loop error; continuing")
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
