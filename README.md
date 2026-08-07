# Internal Application Deployment Platform

A small internal PaaS. An employee asks Claude Code to deploy an app; the platform turns a
Git commit into a scanned, immutable image and serves it on a private URL. No Git, Docker
or infrastructure knowledge is required of the user.

Kubernetes is deliberately not used. See `docs/adr/` for why, and section 12 of the plan
for the triggers that would justify changing that.

## Build stages

| Stage | Status | What it does |
| --- | --- | --- |
| A | done | Traefik routes app containers by label; runtime adapter applies the security floor |
| B | done | FastAPI + Postgres: apps, deployments, state machine, RBAC, audit |
| C | done | Build worker: GitHub ref to commit, Buildpack, vulnerability scan, registry digest |
| D | done | Deploy worker: verify off-network, write the route, cut over, roll back |
| E | done | MCP server so Claude Code can drive it |
| F | next | Move to Proxmox VMs, real DNS and TLS, SSO |

`STATE.json` holds the current status and the decisions taken.

## Running it locally

Everything runs against local Docker. Nothing here needs a VM yet.

```sh
# infrastructure
docker compose -f infra/traefik/compose.yml up -d     # edge router on :80, dashboard :8090
docker compose -f infra/traefik/registry.yml up -d    # OCI registry on :5001
docker compose -f infra/postgres.yml up -d            # platform metadata on :5434

uv sync
uv run python -m api.db                               # apply migrations

# control plane
export PAAS_DEV_TOKENS='{"tok-lead":{"sub":"you@corp","email":"you@corp","groups":["grp-finance"]}}'
uv run uvicorn api.main:application --port 8100

# build worker (needs pack and trivy on PATH)
export PAAS_GITHUB_TOKEN=$(gh auth token) PAAS_GITHUB_OWNER=<your-github-account>
uv run python -m workers.builder.main

# deploy worker (needs access to the Docker socket)
uv run python -m workers.deployer.main
```

The MCP server is configured in `.mcp.json`. Set `PAAS_API_TOKEN` to your platform token
and Claude Code can then create, deploy, inspect and roll back applications by name.

```sh
uv run pytest -q
```

## Layout

```
api/          control plane: routes, services, state machine, migrations
workers/      build and deploy workers, and the Postgres-backed job queue
runtime/      runtime adapter; the only module that knows Docker exists
infra/        Traefik, registry, platform database
sample-apps/  reference app matching the v1 application contract
docs/adr/     architecture decisions
```

## Design rules this codebase follows

- A deployment's state is only ever changed through the state machine in `api/state.py`.
- Identity comes from a verified token. No code path reads a user identity from a request body.
- The runtime adapter applies resource limits, drops capabilities and forbids host access
  regardless of what the caller asked for. Callers may request less, never more.
- Images are deployed by digest, never by tag.
- Denials are audited on a separate connection so they survive the request rollback.
- A release is verified before it can receive traffic. The candidate starts on the app's
  own network where the edge router cannot reach it, is probed there, and only then joins
  the ingress network and gets a route. A release that never becomes healthy is removed and
  the previous one is never touched.
- Routing is derived from the database and polled by the edge router, so it cannot drift
  from recorded state. Two other approaches were tried and dropped: container labels, which
  died silently with Traefik's Docker event stream, and route files, whose changes did not
  reach Traefik through a Docker bind mount. Polling also means Traefik needs no Docker socket.
- The MCP server holds no credentials beyond the caller's token and talks only to the
  Platform API. It exposes intent, never infrastructure: there is no tool that runs a
  command, reads a file, queries the database or fetches a URL.

## Note on credentials

`paas-dev-only` is a local development database password and is meant to be public. Real
deployments take `PAAS_DATABASE_URL` from the environment. No production credential belongs
in this repository.
