"""Turns a validated app spec into a docker run command.

This is the only place that knows Docker exists. The Platform API decides *whether* a
deployment is allowed; this decides *how* it runs, and it always applies the security
floor regardless of what the caller asked for. Swapping Docker for Nomad or Kubernetes
later means replacing this module and nothing above it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

INGRESS_NETWORK = "paas-ingress"
APP_DOMAIN = "apps.localhost"  # stage F: apps.toyintest.org

# Server-side ceilings. A caller may ask for less; asking for more is rejected.
MAX_CPU = 2.0
MAX_MEMORY_MB = 2048
MAX_PIDS = 256

SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{1,38}[a-z0-9]$")
# Env keys the platform owns. A caller setting these could redirect traffic or fake a release.
RESERVED_ENV = frozenset({"PORT", "RELEASE", "PATH", "HOME"})


class PolicyError(ValueError):
    """The requested spec violates a platform rule. Deployment must not proceed."""


@dataclass(frozen=True)
class AppSpec:
    slug: str
    image: str  # must be digest-pinned: repo@sha256:...
    port: int = 8080
    health_path: str = "/health"
    cpu: float = 0.5
    memory_mb: int = 512
    env: dict[str, str] = field(default_factory=dict)


def validate(spec: AppSpec) -> None:
    if not SLUG_RE.match(spec.slug):
        raise PolicyError(f"invalid slug {spec.slug!r}: must be lowercase, 3-40 chars, a-z0-9-")
    if "@sha256:" not in spec.image:
        raise PolicyError(f"image {spec.image!r} is not digest-pinned; releases must be immutable")
    if not 1 <= spec.port <= 65535:
        raise PolicyError(f"port {spec.port} out of range")
    if not spec.health_path.startswith("/"):
        raise PolicyError(f"health_path {spec.health_path!r} must start with /")
    if not 0 < spec.cpu <= MAX_CPU:
        raise PolicyError(f"cpu {spec.cpu} exceeds ceiling {MAX_CPU}")
    if not 0 < spec.memory_mb <= MAX_MEMORY_MB:
        raise PolicyError(f"memory_mb {spec.memory_mb} exceeds ceiling {MAX_MEMORY_MB}")
    for key in spec.env:
        if key in RESERVED_ENV:
            raise PolicyError(f"env key {key!r} is reserved by the platform")


def hostname(slug: str) -> str:
    return f"{slug}.{APP_DOMAIN}"


def container_name(slug: str, release_id: str) -> str:
    return f"app-{slug}-{release_id}"


def build_run_args(spec: AppSpec, release_id: str) -> list[str]:
    """Full argv for `docker`. Security flags are appended last so no caller input can undo them."""
    validate(spec)
    host = hostname(spec.slug)
    router = f"{spec.slug}-{release_id}"

    args = [
        "docker", "run", "--detach",
        "--name", container_name(spec.slug, release_id),
        "--network", INGRESS_NETWORK,
        "--restart", "unless-stopped",
        # Resource ceilings
        "--cpus", str(spec.cpu),
        "--memory", f"{spec.memory_mb}m",
        "--pids-limit", str(MAX_PIDS),
        "--log-opt", "max-size=10m", "--log-opt", "max-file=3",
        # Platform-owned environment
        "--env", f"PORT={spec.port}",
        "--env", f"RELEASE={release_id}",
    ]
    for key, value in sorted(spec.env.items()):
        args += ["--env", f"{key}={value}"]

    args += [
        # Traefik discovers the route from these labels. No published host port.
        "--label", "traefik.enable=true",
        "--label", f"traefik.docker.network={INGRESS_NETWORK}",
        "--label", f"traefik.http.routers.{router}.rule=Host(`{host}`)",
        "--label", f"traefik.http.routers.{router}.entrypoints=web",
        "--label", f"traefik.http.services.{router}.loadbalancer.server.port={spec.port}",
        "--label", f"paas.app={spec.slug}",
        "--label", f"paas.release={release_id}",
        # Security floor. Not configurable by anyone.
        "--user", "10001:10001",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "--health-cmd",
        f"python3 -c \"import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:{spec.port}{spec.health_path}').status==200 else 1)\"",
        "--health-interval", "5s",
        "--health-retries", "3",
        "--health-start-period", "10s",
        spec.image,
    ]
    return args
