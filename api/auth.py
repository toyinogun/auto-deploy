"""Who is calling.

The rule from the plan: identity is derived from a trusted token and never from a field
the caller supplies. The MCP server can pass any JSON it likes; it cannot claim to be
someone else, because nothing here reads a user field from the request body.

Two verifiers share one seam. DevTokenVerifier is a real verifier over a static token
map and refuses to start outside a development environment. Stage F adds OIDCVerifier,
which validates a signed JWT against the provider's JWKS. Routes never know which is in use.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Protocol


class AuthError(Exception):
    """No valid credential. Maps to HTTP 401."""


class Forbidden(Exception):
    """Valid credential, insufficient rights. Maps to HTTP 403."""


@dataclass(frozen=True)
class Principal:
    subject: str
    email: str
    groups: frozenset[str]
    display_name: str = ""

    def in_any(self, groups: frozenset[str]) -> bool:
        return bool(self.groups & groups)


class TokenVerifier(Protocol):
    def verify(self, credential: str) -> Principal: ...


class DevTokenVerifier:
    """Static bearer tokens from PAAS_DEV_TOKENS, for local development only.

    Format: {"tok-alice": {"sub": "alice", "email": "a@x", "groups": ["finance"]}}
    """

    def __init__(self, tokens: dict[str, dict]):
        if os.environ.get("PAAS_ENV", "dev") == "production":
            raise RuntimeError("DevTokenVerifier must never run in production")
        self._principals = {
            token: Principal(
                subject=claims["sub"],
                email=claims.get("email", ""),
                groups=frozenset(claims.get("groups", [])),
                display_name=claims.get("name", ""),
            )
            for token, claims in tokens.items()
        }

    def verify(self, credential: str) -> Principal:
        principal = self._principals.get(credential)
        if principal is None:
            raise AuthError("unknown or expired token")
        return principal


def verifier_from_env() -> TokenVerifier:
    env = os.environ.get("PAAS_ENV", "dev")
    if env == "production":
        # Stage F wires OIDCVerifier here. Failing loudly beats silently accepting dev tokens.
        raise RuntimeError("no production token verifier configured yet (stage F)")
    return DevTokenVerifier(json.loads(os.environ.get("PAAS_DEV_TOKENS", "{}")))


def principal_from_header(header: str | None, verifier: TokenVerifier) -> Principal:
    if not header:
        raise AuthError("missing Authorization header")
    scheme, _, credential = header.partition(" ")
    if scheme.lower() != "bearer" or not credential:
        raise AuthError("expected 'Authorization: Bearer <token>'")
    return verifier.verify(credential)
