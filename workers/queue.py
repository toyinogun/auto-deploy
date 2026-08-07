"""Job queue.

ponytail: Postgres is the queue. `for update skip locked` lets several workers pull from
the same table without stepping on each other, and the jobs already live here. Add a
broker only if job volume ever outgrows a single table, which for a departmental tool it
will not.

Claiming goes through the state machine like every other transition, so there is still
exactly one place that decides what state a deployment may move to.
"""

from __future__ import annotations

from psycopg import Connection

from api.services import deployments as svc
from api.state import State

# The first state each kind of job moves to when a worker picks it up.
FIRST_STATE = {"BUILD": State.FETCHING, "ROLLBACK": State.DEPLOYING}


def claim(conn: Connection, worker_id: str, kind: str = "BUILD") -> dict | None:
    """Take the oldest queued job of this kind, or return None if there is nothing to do."""
    row = conn.execute(
        "select id from deployments where state = 'QUEUED' and kind = %s"
        " order by created_at for update skip locked limit 1",
        (kind,),
    ).fetchone()
    if row is None:
        return None

    deployment_id = str(row["id"])
    conn.execute(
        "update deployments set claimed_at = now(), worker_id = %s where id = %s",
        (worker_id, deployment_id),
    )
    svc.advance(conn, deployment_id, FIRST_STATE[kind], f"claimed by {worker_id}")
    return svc.get(conn, deployment_id)


def reap_stale(conn: Connection, lease_seconds: int = 1800) -> list[str]:
    """Fail jobs whose worker died. Returns the deployment ids that were reaped."""
    rows = conn.execute(
        "select id from deployments where claimed_at is not null"
        " and state not in ('HEALTHY', 'FAILED', 'ROLLED_BACK')"
        " and claimed_at < now() - make_interval(secs => %s)",
        (lease_seconds,),
    ).fetchall()

    reaped = []
    for row in rows:
        deployment_id = str(row["id"])
        svc.advance(
            conn,
            deployment_id,
            State.FAILED,
            f"worker lease expired after {lease_seconds}s",
            failure_code="WORKER_LOST",
            failure_message="the build worker stopped reporting; no image was released",
        )
        reaped.append(deployment_id)
    return reaped


def claim_deployable(conn: Connection, worker_id: str) -> dict | None:
    """Take the next job that is ready for the runtime.

    Two kinds qualify: a build that finished pushing its image, and a rollback, which has
    no build phase at all. Both enter the runtime at DEPLOYING.
    """
    row = conn.execute(
        "select id from deployments where"
        " (state = 'PUSHING' and image_digest is not null)"
        " or (state = 'QUEUED' and kind = 'ROLLBACK')"
        " order by created_at for update skip locked limit 1"
    ).fetchone()
    if row is None:
        return None

    deployment_id = str(row["id"])
    conn.execute(
        "update deployments set claimed_at = now(), worker_id = %s where id = %s",
        (worker_id, deployment_id),
    )
    svc.advance(conn, deployment_id, State.DEPLOYING, f"claimed by {worker_id}")
    return svc.get(conn, deployment_id)
