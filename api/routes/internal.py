"""Endpoints consumed by infrastructure, not by people.

Guarded by a shared token rather than user identity: the caller is the edge router, which
has no user. It is never mounted under /v1 so it cannot be mistaken for product API.
"""

from __future__ import annotations

from fastapi import APIRouter, Header

from api.auth import AuthError
from api.deps import Tx
from api.services import routing

router = APIRouter(tags=["internal"])


@router.get("/internal/traefik/config")
def traefik_config(conn: Tx, authorization: str | None = Header(default=None)):
    """The complete set of application routes. Polled by the edge router."""
    if not routing.token_matches(authorization):
        raise AuthError("invalid edge router token")
    return routing.build_config(routing.live_routes(conn))
