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
# Per-app network. A candidate starts here alone, so Traefik cannot see it while it boots.
# Joining the ingress network later is the switch that puts a release into service.
APP_NETWORK_PREFIX = "paas-app-"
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


def app_network(slug: str) -> str:
    return f"{APP_NETWORK_PREFIX}{slug}"


def build_run_args(spec: AppSpec, release_id: str) -> list[str]:
    """Full argv for `docker`. Security flags are appended last so no caller input can undo them."""
    validate(spec)
    host = hostname(spec.slug)
    # Router and service names are stable per app, never per release. Two containers with
    # identical labels become two backends of one service, so a new release can join the
    # load balancer beside the old one instead of fighting it for the hostname.
    router = spec.slug

    args = [
        "docker", "run", "--detach",
        "--name", container_name(spec.slug, release_id),
        "--network", app_network(spec.slug),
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
        # Inventory labels. Routing is written to the edge router by the deploy worker,
        # not discovered from these; see runtime/adapters/traefik_routes.py.
        "--label", f"paas.app={spec.slug}",
        "--label", f"paas.release={release_id}",
        # The deploy worker reads these to probe the container from outside. Buildpack
        # images carry no shell tooling, so an in-container health command cannot be
        # written in a language-agnostic way; the probe runs in its own container instead.
        "--label", f"paas.port={spec.port}",
        "--label", f"paas.health_path={spec.health_path}",
        # Security floor. Not configurable by anyone.
        "--user", "10001:10001",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        spec.image,
    ]
    return args
