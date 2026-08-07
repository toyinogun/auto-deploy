"""HTTP client for the Platform API.

The whole surface the MCP server is allowed to touch. No Docker, no database, no shell, no
file access, no arbitrary URLs. If a tool cannot be expressed through these calls, it does
not belong in the MCP server; it belongs in the Platform API where policy is enforced.
"""

from __future__ import annotations

import os
import re

import httpx

TIMEOUT = 30

# Never echo these back to the model, whatever the API returns.
SECRETISH = re.compile(
    r"(?i)(bearer\s+\S+|gh[pousr]_[A-Za-z0-9]{10,}|password=\S+|token[\"':=\s]+\S+)"
)


class PlatformError(Exception):
    """A call failed. The message has already been redacted and is safe to show."""


def base_url() -> str:
    return os.environ.get("PAAS_API_URL", "http://127.0.0.1:8100").rstrip("/")


def token() -> str:
    value = os.environ.get("PAAS_API_TOKEN", "").strip()
    if not value:
        raise PlatformError(
            "PAAS_API_TOKEN is not set; the deployment platform cannot identify you"
        )
    return value


def redact(text: str) -> str:
    return SECRETISH.sub("[redacted]", text)


def call(method: str, path: str, *, json: dict | None = None, headers: dict | None = None) -> dict:
    request_headers = {"Authorization": f"Bearer {token()}"} | (headers or {})
    try:
        response = httpx.request(
            method, f"{base_url()}{path}", json=json, headers=request_headers, timeout=TIMEOUT
        )
    except httpx.HTTPError as exc:
        raise PlatformError(f"cannot reach the deployment platform: {redact(str(exc))}") from None

    if response.status_code >= 400:
        raise PlatformError(_explain(response))
    if not response.content:
        return {}
    return response.json()


def _explain(response: httpx.Response) -> str:
    """Turn an API error into something a non-technical user can act on."""
    try:
        body = response.json()
        detail = redact(str(body.get("detail", "")))
        code = body.get("error", "")
    except ValueError:
        detail, code = redact(response.text[:300]), ""

    friendly = {
        "unauthenticated": "You are not signed in to the deployment platform.",
        "forbidden": "You do not have permission to do that for this application.",
        "not_found": "That application or deployment does not exist.",
        "deployment_in_flight": "A deployment is already running for this application.",
        "policy_violation": "That request breaks a platform rule.",
        "invalid_transition": "That deployment has already finished.",
    }.get(code)

    parts = [p for p in (friendly, detail) if p]
    return " ".join(parts) or f"the platform returned HTTP {response.status_code}"
