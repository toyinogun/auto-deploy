"""Releases: the known-good images an app can be running or rolled back to.

A release row is written only after a health probe passed. That is what makes rollback
meaningful: every candidate it offers was serving traffic successfully at some point.
"""

from __future__ import annotations

import hashlib
import json

from psycopg import Connection


def config_hash(app: dict) -> str:
    """Fingerprint of the runtime configuration, so a rollback restores config too."""
    material = json.dumps(
        {
            "port": app["port"],
            "health_path": app["health_path"],
            "cpu": str(app["cpu"]),
            "memory_mb": app["memory_mb"],
        },
        sort_keys=True,
    )
    return hashlib.sha256(material.encode()).hexdigest()[:16]


def promote(
    conn: Connection,
    app: dict,
    deployment_id: str,
    image_digest: str,
    commit_sha: str,
    container_name: str,
) -> dict:
    """Make this the current release. The previous one stops being current in the same step."""
    conn.execute(
        "update releases set is_current = false, retired_at = now()"
        " where app_id = %s and is_current",
        (app["id"],),
    )
    return conn.execute(
        "insert into releases (app_id, deployment_id, image_digest, commit_sha, config_hash,"
        " container_name, is_current) values (%s, %s, %s, %s, %s, %s, true) returning *",
        (app["id"], deployment_id, image_digest, commit_sha, config_hash(app), container_name),
    ).fetchone()


def current(conn: Connection, app_id: str) -> dict | None:
    return conn.execute(
        "select * from releases where app_id = %s and is_current", (app_id,)
    ).fetchone()


def rollback_candidates(conn: Connection, app_id: str, limit: int = 5) -> list[dict]:
    """Previous healthy releases, newest first. The current one is not a candidate."""
    return conn.execute(
        "select * from releases where app_id = %s and not is_current"
        " order by healthy_at desc limit %s",
        (app_id, limit),
    ).fetchall()


def previous(conn: Connection, app_id: str) -> dict | None:
    candidates = rollback_candidates(conn, app_id, limit=1)
    return candidates[0] if candidates else None
