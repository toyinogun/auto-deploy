"""Provisioning the application's GitHub repository.

The employee never types a Git command and never receives a Git credential from the
platform. This endpoint is idempotent: calling it again returns the existing repository
rather than creating a second one, because Claude will retry.
"""

from __future__ import annotations

import os

import httpx
from psycopg import Connection

from workers.builder.github import API, REPO_RE, SourceError, token


def owner() -> str:
    """The account or organisation that holds application repositories."""
    value = os.environ.get("PAAS_GITHUB_OWNER", "").strip()
    if not value:
        raise SourceError("PAAS_GITHUB_OWNER is not configured on the platform")
    return value


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token()}",
        "Accept": "application/vnd.github+json",
    }


def _exists(repo: str) -> bool:
    response = httpx.get(f"{API}/repos/{repo}", headers=_headers(), timeout=20)
    if response.status_code == 200:
        return True
    if response.status_code == 404:
        return False
    raise SourceError(f"GitHub returned {response.status_code} checking {repo}")


def _create(name: str) -> None:
    account = owner()
    # A user account and an organisation use different endpoints.
    me = httpx.get(f"{API}/user", headers=_headers(), timeout=20)
    if me.status_code != 200:
        raise SourceError(f"GitHub returned {me.status_code} identifying the platform account")
    is_org = me.json().get("login") != account

    url = f"{API}/orgs/{account}/repos" if is_org else f"{API}/user/repos"
    response = httpx.post(
        url,
        headers=_headers(),
        json={
            "name": name,
            "private": True,  # internal applications are never public
            "auto_init": True,  # so the first deploy has a commit to resolve
            "description": "Managed by the internal deployment platform",
        },
        timeout=30,
    )
    if response.status_code not in (200, 201):
        raise SourceError(
            f"GitHub returned {response.status_code} creating {name}: "
            f"{response.json().get('message', '')}"
        )


def provision(conn: Connection, app: dict) -> str:
    """Return the app's repository, creating it on first call."""
    if app["repo"]:
        return app["repo"]

    repo = f"{owner()}/{app['slug']}"
    if not REPO_RE.match(repo):
        raise SourceError(f"derived an invalid repository name {repo!r}")
    if not _exists(repo):
        _create(app["slug"])

    conn.execute("update apps set repo = %s where id = %s", (repo, app["id"]))
    return repo
