"""What the caller is allowed to do.

Roles are ranked: an app-admin can do anything a deployer can, a deployer anything a
viewer can. Rights come from directory-group membership recorded in app_access, so
removing someone from a group in the directory removes their access here too.
"""

from __future__ import annotations

import os

from psycopg import Connection

from api.auth import Forbidden, Principal
from api.services.apps import valid_id as apps_valid_id

ROLE_RANK = {"viewer": 0, "deployer": 1, "app-admin": 2}


def platform_admin_group() -> str | None:
    return os.environ.get("PAAS_PLATFORM_ADMIN_GROUP") or None


def roles_for(conn: Connection, principal: Principal, app_id: str) -> frozenset[str]:
    app_id = apps_valid_id(app_id)
    if not principal.groups:
        return frozenset()
    rows = conn.execute(
        "select role from app_access where app_id = %s and directory_group_id = any(%s)",
        (app_id, list(principal.groups)),
    ).fetchall()
    return frozenset(r["role"] for r in rows)


def effective_rank(conn: Connection, principal: Principal, app_id: str) -> int:
    admin_group = platform_admin_group()
    if admin_group and admin_group in principal.groups:
        return ROLE_RANK["app-admin"]
    roles = roles_for(conn, principal, app_id)
    return max((ROLE_RANK[r] for r in roles), default=-1)


def require(conn: Connection, principal: Principal, app_id: str, role: str) -> None:
    """Raise Forbidden unless the principal holds at least `role` on the app."""
    needed = ROLE_RANK[role]
    if effective_rank(conn, principal, app_id) < needed:
        # Deliberately vague to the caller; the audit log records the detail.
        raise Forbidden(f"requires {role} on this application")
