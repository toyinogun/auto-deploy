"""Creating and reading applications.

The platform, not the user, owns the slug and the hostname. A user who could choose a
hostname could shadow an existing internal service.
"""

from __future__ import annotations

import uuid

import re
import unicodedata

from psycopg import Connection

from api.auth import Forbidden, Principal
from api.models import AppOut, CreateApp
from runtime.adapters.docker_adapter import SLUG_RE, hostname


def slugify(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)[:40].strip("-")
    if not SLUG_RE.match(slug):
        raise ValueError(f"cannot derive a valid slug from name {name!r}")
    return slug


def _unique_slug(conn: Connection, base: str) -> str:
    """Append -2, -3 ... rather than failing, so two teams can both have a 'dashboard'."""
    slug, suffix = base, 1
    while conn.execute("select 1 from apps where slug = %s", (slug,)).fetchone():
        suffix += 1
        tail = f"-{suffix}"
        slug = base[: 40 - len(tail)].rstrip("-") + tail
    return slug


def ensure_user(conn: Connection, principal: Principal) -> str:
    row = conn.execute(
        "insert into users (subject, email, display_name) values (%s, %s, %s)"
        " on conflict (subject) do update set email = excluded.email"
        " returning id",
        (principal.subject, principal.email, principal.display_name),
    ).fetchone()
    return str(row["id"])


def create(conn: Connection, principal: Principal, body: CreateApp) -> AppOut:
    team = conn.execute(
        "select id, directory_group_id from teams where name = %s", (body.team,)
    ).fetchone()
    if team is None:
        raise LookupError(f"unknown team {body.team!r}")
    # Only members of the owning team may create apps under it.
    if team["directory_group_id"] and team["directory_group_id"] not in principal.groups:
        raise Forbidden(f"not a member of team {body.team!r}")

    user_id = ensure_user(conn, principal)
    slug = _unique_slug(conn, slugify(body.name))
    row = conn.execute(
        "insert into apps (slug, name, team_id, hostname, health_path, port, cpu, memory_mb,"
        " created_by) values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning *",
        (
            slug, body.name, team["id"], hostname(slug), body.health_path,
            body.port, body.cpu, body.memory_mb, user_id,
        ),
    ).fetchone()

    # The creator's team always gets app-admin; extra groups get view access.
    groups = {(team["directory_group_id"], "app-admin")} if team["directory_group_id"] else set()
    groups |= {(g, "viewer") for g in body.access_groups}
    for group_id, role in groups:
        conn.execute(
            "insert into app_access (app_id, directory_group_id, role) values (%s, %s, %s)"
            " on conflict do nothing",
            (row["id"], group_id, role),
        )
    return to_out(row)


def to_out(row: dict, current_release: str | None = None) -> AppOut:
    return AppOut(
        id=str(row["id"]),
        slug=row["slug"],
        name=row["name"],
        hostname=row["hostname"],
        url=f"http://{row['hostname']}",
        repo=row["repo"],
        status=row["status"],
        cpu=float(row["cpu"]),
        memory_mb=row["memory_mb"],
        health_path=row["health_path"],
        port=row["port"],
        current_release=current_release,
        created_at=row["created_at"],
    )


def get(conn: Connection, app_id: str) -> dict:
    app_id = valid_id(app_id)
    row = conn.execute("select * from apps where id = %s", (app_id,)).fetchone()
    if row is None:
        raise LookupError("app not found")
    return row


def current_release_digest(conn: Connection, app_id: str) -> str | None:
    app_id = valid_id(app_id)
    row = conn.execute(
        "select image_digest from releases where app_id = %s and is_current", (app_id,)
    ).fetchone()
    return row["image_digest"] if row else None

def valid_id(value: str) -> str:
    """Identifiers come from a model, which can hallucinate them. Reject a malformed one
    as not-found rather than letting the database raise and surface a 500."""
    try:
        uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        raise LookupError("not found") from None
    return str(value)
