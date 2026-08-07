"""Creating deployment jobs and moving them through the state machine.

Every state change goes through advance(), which checks the transition and appends an
event in the same transaction. There is no other way to write the state column.
"""

from __future__ import annotations

import uuid

from psycopg import Connection

from api.auth import Principal
from api.state import State, check_transition
from api.models import DeploymentOut


class DuplicateInFlight(Exception):
    """This app already has a deployment running. Queueing a second would race it."""


IN_FLIGHT = tuple(s.value for s in State if s not in {State.HEALTHY, State.FAILED, State.ROLLED_BACK})


def create(
    conn: Connection,
    principal_user_id: str,
    app_id: str,
    git_ref: str,
    *,
    kind: str = "BUILD",
    idempotency_key: str | None = None,
) -> DeploymentOut:
    if idempotency_key:
        existing = conn.execute(
            "select * from deployments where app_id = %s and idempotency_key = %s",
            (app_id, idempotency_key),
        ).fetchone()
        if existing:
            return to_out(existing)  # A retry returns the original job, not a new one.

    running = conn.execute(
        "select id from deployments where app_id = %s and state = any(%s) limit 1",
        (app_id, list(IN_FLIGHT)),
    ).fetchone()
    if running:
        raise DuplicateInFlight(f"deployment {running['id']} is already running for this app")

    row = conn.execute(
        "insert into deployments (app_id, kind, requested_ref, idempotency_key, requested_by)"
        " values (%s, %s, %s, %s, %s) returning *",
        (app_id, kind, git_ref, idempotency_key, principal_user_id),
    ).fetchone()
    _append_event(conn, str(row["id"]), State.QUEUED, f"queued for ref {git_ref}")
    return to_out(row)


def advance(
    conn: Connection,
    deployment_id: str,
    to: State,
    message: str | None = None,
    **fields: object,
) -> DeploymentOut:
    """Move one deployment to a new state. Rejects an illegal transition."""
    row = conn.execute(
        "select * from deployments where id = %s for update", (deployment_id,)
    ).fetchone()
    if row is None:
        raise LookupError("deployment not found")
    check_transition(State(row["state"]), to)

    allowed = {"commit_sha", "image_digest", "failure_code", "failure_message"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError(f"cannot set {sorted(unknown)} on a deployment")

    assignments = ", ".join(f"{k} = %s" for k in fields)
    sql = "update deployments set state = %s, updated_at = now()"
    params: list[object] = [to.value]
    if assignments:
        sql += ", " + assignments
        params += list(fields.values())
    sql += " where id = %s returning *"
    params.append(deployment_id)

    updated = conn.execute(sql, params).fetchone()
    _append_event(conn, deployment_id, to, message)
    return to_out(updated)


def _append_event(conn: Connection, deployment_id: str, state: State, message: str | None) -> None:
    conn.execute(
        "insert into deployment_events (deployment_id, seq, state, message)"
        " select %s, coalesce(max(seq), 0) + 1, %s, %s from deployment_events"
        " where deployment_id = %s",
        (deployment_id, state.value, message, deployment_id),
    )


def get(conn: Connection, deployment_id: str) -> dict:
    deployment_id = valid_id(deployment_id)
    row = conn.execute("select * from deployments where id = %s", (deployment_id,)).fetchone()
    if row is None:
        raise LookupError("deployment not found")
    return row


def events(conn: Connection, deployment_id: str) -> list[dict]:
    deployment_id = valid_id(deployment_id)
    return conn.execute(
        "select seq, state, message, created_at from deployment_events"
        " where deployment_id = %s order by seq",
        (deployment_id,),
    ).fetchall()


def to_out(row: dict) -> DeploymentOut:
    return DeploymentOut(
        id=str(row["id"]),
        app_id=str(row["app_id"]),
        kind=row["kind"],
        state=row["state"],
        requested_ref=row["requested_ref"],
        commit_sha=row["commit_sha"],
        image_digest=row["image_digest"],
        failure_code=row["failure_code"],
        failure_message=row["failure_message"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )

def valid_id(value: str) -> str:
    """Identifiers come from a model, which can hallucinate them. Reject a malformed one
    as not-found rather than letting the database raise and surface a 500."""
    try:
        uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise LookupError("not found") from None
    return str(value)
