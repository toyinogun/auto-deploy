"""Writes the edge router's configuration.

One file per application, holding one router and one service. The service points at the
container by name; Docker's DNS on the ingress network resolves it, so a release swap is a
one-line change to this file rather than a container label the router might never notice.

Files are written atomically. Traefik watches the directory and reloads on change, and a
half-written file would be a parse error that takes an app offline.
"""

from __future__ import annotations

import os
import pathlib
import tempfile

from runtime.adapters.docker_adapter import SLUG_RE

DEFAULT_DIR = pathlib.Path(__file__).resolve().parents[2] / "infra" / "traefik" / "dynamic"


class RouteError(Exception):
    """The route could not be written. Message is safe to show a user."""


def routes_dir() -> pathlib.Path:
    path = pathlib.Path(os.environ.get("PAAS_TRAEFIK_DIR", DEFAULT_DIR))
    path.mkdir(parents=True, exist_ok=True)
    return path


def route_file(slug: str) -> pathlib.Path:
    if not SLUG_RE.match(slug):
        raise RouteError(f"refusing to write a route file for invalid slug {slug!r}")
    return routes_dir() / f"{slug}.yml"


def render(slug: str, hostname: str, container: str, port: int) -> str:
    # Values are constrained upstream: slug by SLUG_RE, hostname derived from the slug,
    # container name built by the platform, port validated as an integer.
    return (
        "http:\n"
        "  routers:\n"
        f"    {slug}:\n"
        f"      rule: Host(`{hostname}`)\n"
        "      entryPoints: [web]\n"
        f"      service: {slug}\n"
        "  services:\n"
        f"    {slug}:\n"
        "      loadBalancer:\n"
        "        servers:\n"
        f"          - url: http://{container}:{port}\n"
    )


def write(slug: str, hostname: str, container: str, port: int) -> pathlib.Path:
    target = route_file(slug)
    content = render(slug, hostname, container, port)
    # Write beside the target then rename, so Traefik never reads a partial file.
    handle, temp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{slug}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, target)
    except OSError as exc:
        pathlib.Path(temp_name).unlink(missing_ok=True)
        raise RouteError(f"could not write the route for {slug}: {exc}") from None
    return target


def remove(slug: str) -> None:
    route_file(slug).unlink(missing_ok=True)


def current_container(slug: str) -> str | None:
    """Which container the live route points at, read back from the file."""
    path = route_file(slug)
    if not path.exists():
        return None
    for line in path.read_text().splitlines():
        if "- url: http://" in line:
            return line.split("http://", 1)[1].rsplit(":", 1)[0]
    return None
