"""Deploy worker.

Picks up work the build worker finished (state PUSHING) and rollback jobs (kind ROLLBACK),
then walks DEPLOYING to VERIFYING to HEALTHY or ROLLED_BACK.

The rule that shapes this file: an unhealthy release never replaces a working one. The
candidate is started off the ingress network, so until its health probe passes it receives
no traffic at all. If it never passes, the candidate is removed and the previous release
was never touched.
"""

from __future__ import annotations

import logging
import os
import socket
import time

from api import db
from api.services import apps as apps_svc
from api.services import deployments as svc
from api.services import releases as releases_svc
from api.state import State
from runtime.adapters import docker_runtime as runtime
from runtime.adapters import traefik_routes as routes
from runtime.adapters.docker_adapter import AppSpec, PolicyError
from workers import queue

log = logging.getLogger("deployer")

POLL_SECONDS = float(os.environ.get("PAAS_DEPLOYER_POLL_SECONDS", "2"))
HEALTH_TIMEOUT = int(os.environ.get("PAAS_HEALTH_TIMEOUT_SECONDS", "120"))


def worker_id() -> str:
    return f"deployer-{socket.gethostname()}-{os.getpid()}"


def release_id(deployment_id: str) -> str:
    """Short, stable, and safe in a container name."""
    return "rel" + deployment_id.replace("-", "")[:12]


def spec_for(app: dict, image_digest: str) -> AppSpec:
    return AppSpec(
        slug=app["slug"],
        image=image_digest,
        port=app["port"],
        health_path=app["health_path"],
        cpu=float(app["cpu"]),
        memory_mb=app["memory_mb"],
    )


def fail(deployment_id: str, code: str, message: str) -> None:
    with db.pool().connection() as conn:
        svc.advance(
            conn, deployment_id, State.FAILED, message[:500],
            failure_code=code, failure_message=message[:2000],
        )
    log.warning("deployment %s failed: %s %s", deployment_id, code, message[:200])


def run_job(job: dict) -> None:
    deployment_id = str(job["id"])
    is_rollback = job["kind"] == "ROLLBACK"

    with db.pool().connection() as conn:
        app = apps_svc.get(conn, str(job["app_id"]))
        live = releases_svc.current(conn, str(job["app_id"]))

    digest = job["image_digest"]
    commit_sha = job["commit_sha"]
    if not digest:
        fail(deployment_id, "NO_IMAGE", "no image digest was recorded for this deployment")
        return

    candidate = f"app-{app['slug']}-{release_id(deployment_id)}"
    try:
        spec = spec_for(app, digest)
        runtime.start_candidate(spec, release_id(deployment_id))
    except (PolicyError, runtime.RuntimeError_) as exc:
        runtime.remove(candidate)
        fail(deployment_id, "START_FAILED", str(exc))
        return

    with db.pool().connection() as conn:
        svc.advance(conn, deployment_id, State.VERIFYING,
                    f"waiting up to {HEALTH_TIMEOUT}s for the health probe")

    if not runtime.wait_healthy(spec, candidate, HEALTH_TIMEOUT):
        # The previous release was never touched and is still serving.
        tail = ""
        try:
            tail = runtime.logs(candidate, lines=30)
        except runtime.RuntimeError_:
            pass
        runtime.remove(candidate)
        kept = f"; release {live['image_digest']} is still serving" if live else ""
        fail(
            deployment_id, "HEALTH_FAILED",
            f"the new release did not become healthy within {HEALTH_TIMEOUT}s{kept}\n{tail}",
        )
        return

    # Healthy. Join the load balancer, then drain the old release out of it.
    previous_route = routes.current_container(app["slug"])
    try:
        runtime.put_into_service(candidate)
        routes.write(app["slug"], app["hostname"], candidate, app["port"])
    except (runtime.RuntimeError_, routes.RouteError) as exc:
        runtime.remove(candidate)
        fail(deployment_id, "ROUTE_FAILED", str(exc))
        return

    # Prove the route works before retiring anything. If the edge router has not noticed
    # the new backend, nudge it and check again.
    if not runtime.wait_route(app["hostname"], app["health_path"], timeout_seconds=60):
        # Put the route back the way it was, so a failed release cannot take the app down.
        if previous_route:
            routes.write(app["slug"], app["hostname"], previous_route, app["port"])
        else:
            routes.remove(app["slug"])
        runtime.remove(candidate)
        kept = f"; release {live['image_digest']} is still serving" if live else ""
        fail(deployment_id, "ROUTE_FAILED",
             f"the edge router never served {app['hostname']} for this release{kept}")
        return

    if live and live["container_name"] and live["container_name"] != candidate:
        runtime.retire(live["container_name"])

    final = State.ROLLED_BACK if is_rollback else State.HEALTHY
    with db.pool().connection() as conn:
        releases_svc.promote(conn, app, deployment_id, digest, commit_sha or "", candidate)
        svc.advance(conn, deployment_id, final, f"serving at http://{app['hostname']}")
    log.info("deployment %s %s at %s", deployment_id, final, app["hostname"])


def tick() -> bool:
    with db.pool().connection() as conn:
        job = queue.claim_deployable(conn, worker_id())
    if job is None:
        return False
    run_job(job)
    return True


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    log.info("deploy worker %s started", worker_id())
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
