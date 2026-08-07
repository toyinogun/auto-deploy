"""Shared FastAPI dependencies: the caller's identity and a database transaction."""

from __future__ import annotations

from typing import Annotated, Iterator

from fastapi import Depends, Header, Request
from psycopg import Connection

from api import db
from api.auth import Principal, principal_from_header


def current_principal(
    request: Request, authorization: str | None = Header(default=None)
) -> Principal:
    return principal_from_header(authorization, request.app.state.verifier)


def transaction() -> Iterator[Connection]:
    """One transaction per request. An unhandled error rolls the whole request back."""
    with db.pool().connection() as conn:
        yield conn


def request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "")


Caller = Annotated[Principal, Depends(current_principal)]
Tx = Annotated[Connection, Depends(transaction)]
ReqId = Annotated[str, Depends(request_id)]
