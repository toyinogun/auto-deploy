"""Source to OCI image, using Cloud Native Buildpacks.

No Dockerfile is read from the repository. Buildpacks detect the language and produce the
image, which keeps the build-time instruction surface out of the user's hands. The plan
allows a Dockerfile escape hatch later, behind a stricter policy gate.

The output that matters is the digest, not the tag. Tags move; digests do not.
"""

from __future__ import annotations

import os
import pathlib
import subprocess

# Pinned centrally. Bumping this rebuilds every app on a known base, which is how base
# image CVEs get fixed for apps nobody is actively working on.
DEFAULT_BUILDER = "paketobuildpacks/builder-jammy-base"
BUILD_TIMEOUT_SECONDS = 1800


class BuildError(Exception):
    """The source could not be turned into an image. Message is safe to show the user."""


def builder_image() -> str:
    return os.environ.get("PAAS_BUILDER_IMAGE", DEFAULT_BUILDER)


def registry() -> str:
    return os.environ.get("PAAS_REGISTRY", "localhost:5001")


def image_tag(slug: str, commit_sha: str) -> str:
    """Tag carries the commit so a human can read it. The digest is what gets deployed."""
    return f"{registry()}/apps/{slug}:git-{commit_sha[:12]}"


def build(source: pathlib.Path, slug: str, commit_sha: str) -> str:
    tag = image_tag(slug, commit_sha)
    result = subprocess.run(
        [
            "pack", "build", tag,
            "--path", str(source),
            "--builder", builder_image(),
            "--pull-policy", "if-not-present",
            # Untrusted source must not reach the build host's environment.
            "--clear-cache",
        ],
        capture_output=True,
        text=True,
        timeout=BUILD_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise BuildError(_useful_tail(result.stdout, result.stderr))
    return tag


def push(tag: str) -> str:
    """Push and return the digest reference the runtime will actually run."""
    pushed = subprocess.run(
        ["docker", "push", "--quiet", tag], capture_output=True, text=True, timeout=600
    )
    if pushed.returncode != 0:
        raise BuildError(_useful_tail(pushed.stdout, pushed.stderr))

    inspected = subprocess.run(
        ["docker", "inspect", "--format", "{{index .RepoDigests 0}}", tag],
        capture_output=True,
        text=True,
    )
    digest = inspected.stdout.strip()
    if "@sha256:" not in digest:
        raise BuildError(f"registry did not return a digest for {tag}")
    return digest


def _useful_tail(stdout: str, stderr: str, lines: int = 25) -> str:
    """Buildpack output is long. Users need the end of it, which holds the actual error."""
    combined = "\n".join(part for part in (stdout, stderr) if part).strip().splitlines()
    return "\n".join(combined[-lines:]) if combined else "no output from the builder"
