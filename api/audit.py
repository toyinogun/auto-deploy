"""Append-only record of who asked for what and whether it was allowed.

Denials matter as much as successes, so every authorization failure is recorded before
the error reaches the caller.
"""

from __future__ import annotations

from psycopg import Connection
from psycopg.types.json import Jsonb

from api import db


def record(
    conn: Connection,
    *,
    actor: str,
    action: str,
    result: str,
    target: str | None = None,
    request_id: str | None = None,
    detail: dict | None = None,
) -> None:
    conn.execute(
        "insert into audit_events (actor, action, target, result, request_id, detail)"
        " values (%s, %s, %s, %s, %s, %s)",
        (actor, action, target, result, request_id, Jsonb(detail or {})),
    )


def record_denial(
    *,
    actor: str,
    action: str,
    result: str = "DENIED",
    target: str | None = None,
    request_id: str | None = None,
    detail: dict | None = None,
) -> None:
    """Audit an outcome that will be followed by an error response.

    Uses its own connection and commits immediately. The request transaction is about to
    roll back, and a denial that disappears with it is a denial nobody can investigate.
    """
    with db.pool().connection() as conn:
        record(
            conn,
            actor=actor,
            action=action,
            target=target,
            result=result,
            request_id=request_id,
            detail=detail,
        )
        conn.commit()
