"""Executes runtime operations against Docker.

Deliberately small. This is the whole set of things the platform is allowed to do to the
runtime host, and the deploy worker is the only process holding these credentials. It
never runs a command built from user input: every argument comes from docker_adapter,
which validated the spec first.

The release switch is a network join, not a label change:

    start candidate on the app network   -> Traefik cannot see it
    wait for the container health probe   -> a broken release never gets traffic
    join the ingress network              -> candidate becomes a second backend
    leave the ingress network (old)       -> old drains out of the load balancer
    remove the old container              -> only then is it gone

Measured on a single host, that sequence serves every request during a cutover. Force
removing the old container without draining it first loses requests.
"""

from __future__ import annotations

import os
import subprocess
import time

from runtime.adapters.docker_adapter import (
    INGRESS_NETWORK,
    AppSpec,
    app_network,
    build_run_args,
    container_name,
)

DOCKER_TIMEOUT = 120

# Probes run in this image, on the app's own network. Buildpack runtime images carry no
# curl, wget or python on PATH, so the probe cannot live inside the application container.
PROBE_IMAGE = os.environ.get("PAAS_PROBE_IMAGE", "curlimages/curl:8.11.1")

# DNS name of the edge router on the ingress network, used to prove a route really works.
INGRESS_HOST = os.environ.get("PAAS_INGRESS_HOST", "traefik")


class RuntimeError_(Exception):
    """A runtime operation failed. Message is safe to show a user."""


def _docker(*args: str, timeout: int = DOCKER_TIMEOUT) -> str:
    result = subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout
    )
    if result.returncode != 0:
        raise RuntimeError_((result.stderr or result.stdout).strip()[:500])
    return result.stdout.strip()


def ensure_networks(slug: str) -> None:
    for network in (INGRESS_NETWORK, app_network(slug)):
        existing = subprocess.run(
            ["docker", "network", "inspect", network], capture_output=True, text=True
        )
        if existing.returncode != 0:
            _docker("network", "create", network)


def start_candidate(spec: AppSpec, release_id: str) -> str:
    """Start the new release where Traefik cannot reach it yet."""
    ensure_networks(spec.slug)
    name = container_name(spec.slug, release_id)
    remove(name)  # a retry of the same release must not collide with its own leftovers
    _docker(*build_run_args(spec, release_id)[1:])
    return name


def probe(slug: str, name: str, port: int, health_path: str, timeout: int = 5) -> bool:
    """One health request, made from a throwaway container on the app's own network.

    Container DNS resolves `name` to the candidate. The application image needs no tools
    of its own, which is what makes this work for any language a Buildpack supports.
    """
    result = subprocess.run(
        [
            "docker", "run", "--rm",
            "--network", app_network(slug),
            PROBE_IMAGE,
            "--silent", "--show-error", "--fail",
            "--max-time", str(timeout),
            "--output", "/dev/null",
            f"http://{name}:{port}{health_path}",
        ],
        capture_output=True, text=True, timeout=timeout + 30,
    )
    return result.returncode == 0


def wait_healthy(
    spec: AppSpec, name: str, timeout_seconds: int = 120, interval: float = 3.0
) -> bool:
    """Block until the health endpoint answers. False means it never did."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not running(name):
            return False  # it exited during startup; no point probing a dead container
        if probe(spec.slug, name, spec.port, spec.health_path):
            return True
        time.sleep(interval)
    return False


def running(name: str) -> bool:
    state = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Running}}", name],
        capture_output=True, text=True,
    )
    return state.returncode == 0 and state.stdout.strip() == "true"


def put_into_service(name: str) -> None:
    """Join the ingress network. From here Traefik can send it traffic."""
    _docker("network", "connect", INGRESS_NETWORK, name)


def route_live(hostname: str, health_path: str, timeout: int = 5) -> bool:
    """Ask Traefik for the app's hostname, the same way a user's browser will."""
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--network", INGRESS_NETWORK, PROBE_IMAGE,
            "--silent", "--show-error", "--fail", "--max-time", str(timeout),
            "--output", "/dev/null",
            "--header", f"Host: {hostname}",
            f"http://{INGRESS_HOST}{health_path}",
        ],
        capture_output=True, text=True, timeout=timeout + 30,
    )
    return result.returncode == 0


def wait_route(hostname: str, health_path: str, timeout_seconds: int = 60) -> bool:
    """Traefik throttles config reloads, and each probe costs a container start, so give
    the route a generous window before deciding it is genuinely broken."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if route_live(hostname, health_path):
            return True
        time.sleep(3)
    return False


def nudge(name: str) -> None:
    """Force the edge router to re-read its configuration.

    Traefik's Docker provider refreshes on container events. Joining a network is not one,
    so an app's first release can sit connected but unrouted, because there is no older
    container whose removal would have triggered the refresh. Restarting the candidate
    emits a start event. It is not yet serving traffic, so this costs nothing but its
    startup time.
    """
    subprocess.run(["docker", "restart", name], capture_output=True, text=True, timeout=60)


def drain(name: str) -> None:
    """Leave the ingress network so Traefik stops choosing it, before it is stopped."""
    subprocess.run(
        ["docker", "network", "disconnect", INGRESS_NETWORK, name],
        capture_output=True, text=True,
    )


def remove(name: str) -> None:
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True)


def retire(name: str, drain_seconds: float = 2.0) -> None:
    """Take a release out of service without dropping in-flight requests."""
    drain(name)
    time.sleep(drain_seconds)  # let Traefik notice the backend has gone
    remove(name)


def logs(name: str, lines: int = 200) -> str:
    result = subprocess.run(
        ["docker", "logs", "--tail", str(lines), name],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError_("no logs available for this release")
    return "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
