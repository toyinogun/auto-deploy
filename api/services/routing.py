"""Generates the edge router's configuration from the database.

Routing is derived, never stored twice. An application is served when it is ACTIVE and has
a current release with a running container, and at no other time. Decommissioning an app or
retiring a release removes its route on the next poll, with nothing to clean up by hand.

This replaced writing route files. Traefik only re-reads files when its file watcher fires,
and through a Docker bind mount that was not dependable: a retracted route stayed live and
a decommissioned address kept answering 502. Polling has no such failure mode.
"""

from __future__ import annotations

import hmac
import os

from psycopg import Connection


def shared_token() -> str:
    value = os.environ.get("PAAS_TRAEFIK_TOKEN", "").strip()
    if not value:
        raise RuntimeError("PAAS_TRAEFIK_TOKEN is not configured")
    return value


def token_matches(presented: str | None) -> bool:
    if not presented:
        return False
    scheme, _, credential = presented.partition(" ")
    if scheme.lower() != "bearer":
        return False
    return hmac.compare_digest(credential, shared_token())


def live_routes(conn: Connection) -> list[dict]:
    return conn.execute(
        "select a.slug, a.hostname, a.port, r.container_name from apps a"
        " join releases r on r.app_id = a.id and r.is_current"
        " where a.status = 'ACTIVE' and r.container_name is not null"
        " order by a.slug"
    ).fetchall()


def build_config(rows: list[dict]) -> dict:
    """Traefik dynamic configuration. Empty when nothing is deployed, which is valid."""
    routers: dict[str, dict] = {}
    services: dict[str, dict] = {}

    for row in rows:
        name = row["slug"]
        routers[name] = {
            "rule": f"Host(`{row['hostname']}`)",
            "entryPoints": ["web"],
            "service": name,
        }
        services[name] = {
            "loadBalancer": {
                "servers": [{"url": f"http://{row['container_name']}:{row['port']}"}]
            }
        }

    return {"http": {"routers": routers, "services": services}}
