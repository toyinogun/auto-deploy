"""Talking to GitHub: resolve a ref to a commit, then fetch exactly that commit.

Two rules drive this module.

A mutable ref like 'main' is only ever a request. It is resolved once, to an immutable
commit SHA, and everything downstream uses the SHA. Two deployments of 'main' minutes
apart can legitimately be different code, and the release record must say which.

The token never appears in argv or in a log line. Git reads it through GIT_ASKPASS, so it
is not visible to `ps` on the build host. Errors are redacted before they propagate.
"""

from __future__ import annotations

import os
import pathlib
import re
import stat
import subprocess
import tempfile

import httpx

REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
API = "https://api.github.com"


class SourceError(Exception):
    """Could not resolve or fetch the requested source. Message is already redacted."""


def token() -> str:
    value = os.environ.get("PAAS_GITHUB_TOKEN", "").strip()
    if not value:
        raise SourceError("PAAS_GITHUB_TOKEN is not set on the build worker")
    return value


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def resolve_ref(repo: str, ref: str) -> str:
    """Turn a branch, tag or short SHA into the full 40-character commit SHA."""
    if not REPO_RE.match(repo):
        raise SourceError(f"invalid repository {repo!r}; expected owner/name")
    secret = token()
    try:
        response = httpx.get(
            f"{API}/repos/{repo}/commits/{ref}",
            headers={
                "Authorization": f"Bearer {secret}",
                "Accept": "application/vnd.github+json",
            },
            timeout=20,
        )
    except httpx.HTTPError as exc:
        raise SourceError(f"cannot reach GitHub: {_redact(str(exc), secret)}") from None

    if response.status_code == 404:
        raise SourceError(f"repository {repo} or ref {ref!r} not found, or not readable")
    if response.status_code != 200:
        raise SourceError(f"GitHub returned {response.status_code} resolving {ref!r}")

    sha = response.json().get("sha", "")
    if not SHA_RE.match(sha):
        raise SourceError(f"GitHub returned an unusable commit id for {ref!r}")
    return sha


def _askpass_script(directory: pathlib.Path) -> pathlib.Path:
    """Git calls this for credentials, so the token stays out of argv."""
    script = directory / "askpass.sh"
    script.write_text('#!/bin/sh\nprintf "%s" "$PAAS_GIT_TOKEN"\n')
    script.chmod(stat.S_IRWXU)  # owner only
    return script


def fetch_commit(repo: str, sha: str, dest: pathlib.Path) -> pathlib.Path:
    """Check out one exact commit into dest. No history, no other branches."""
    if not SHA_RE.match(sha):
        raise SourceError(f"refusing to fetch non-immutable ref {sha!r}")
    secret = token()
    dest.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as helper_dir:
        env = os.environ | {
            "PAAS_GIT_TOKEN": secret,
            "GIT_ASKPASS": str(_askpass_script(pathlib.Path(helper_dir))),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_GLOBAL": "/dev/null",  # ignore the host's git config
        }
        url = f"https://x-access-token@github.com/{repo}.git"
        steps = (
            ["git", "init", "--quiet", "--initial-branch=main"],
            ["git", "remote", "add", "origin", url],
            ["git", "fetch", "--quiet", "--depth", "1", "origin", sha],
            ["git", "checkout", "--quiet", "FETCH_HEAD"],
        )
        for step in steps:
            result = subprocess.run(
                step, cwd=dest, env=env, capture_output=True, text=True, timeout=300
            )
            if result.returncode != 0:
                detail = _redact((result.stderr or result.stdout).strip(), secret)
                raise SourceError(f"git {step[1]} failed: {detail[:500]}")

    # The commit we asked for is the commit we got.
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=dest, capture_output=True, text=True
    ).stdout.strip()
    if head != sha:
        raise SourceError(f"checked out {head} but expected {sha}")
    return dest
