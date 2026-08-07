"""The seven tools Claude is given, and nothing else.

Each one expresses user intent, not an infrastructure primitive. There is deliberately no
tool for running a command, reading a file, listing containers or calling an arbitrary URL:
those would turn the MCP server into a shell with extra steps.

Every function here returns plain data. Errors raise PlatformError, whose message has
already been redacted.
"""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from mcp_server import client

server = MCPServer(
    "internal-deployment-platform",
    instructions=(
        "Deploys internal web applications. The user does not need to know Git, Docker or "
        "any infrastructure. Typical flow: create_app, then create_repository, then "
        "deploy_app, then poll deployment_status until finished is true. Builds take "
        "minutes. Never invent an app_id; get it from create_app or list_apps. "
        "delete_app is destructive and needs the slug confirmed by the user."
    ),
)


def _reads(title: str) -> ToolAnnotations:
    return ToolAnnotations(title=title, read_only_hint=True, destructive_hint=False)


def _writes(title: str, *, destructive: bool = False, idempotent: bool = False) -> ToolAnnotations:
    return ToolAnnotations(
        title=title, read_only_hint=False,
        destructive_hint=destructive, idempotent_hint=idempotent,
    )


def _app_summary(app: dict) -> dict:
    return {
        "app_id": app["id"],
        "name": app["name"],
        "url": app["url"],
        "repository": app.get("repo"),
        "status": app["status"],
        "current_release": app.get("current_release"),
    }


@server.tool(annotations=_writes("Register an application"))
def create_app(name: str, team: str, access_groups: list[str] | None = None) -> dict:
    """Register a new internal application so it can be deployed.

    The platform chooses the address; it cannot be requested. Returns the application id
    needed by the other tools.

    Args:
        name: What the application is called, for example "Budget Planner".
        team: The owning team. You must be a member of it.
        access_groups: Extra directory groups allowed to view the application.
    """
    created = client.call(
        "POST", "/v1/apps",
        json={"name": name, "team": team, "access_groups": access_groups or []},
    )
    return _app_summary(created)


@server.tool(annotations=_writes("Create the source repository", idempotent=True))
def create_repository(app_id: str) -> dict:
    """Create the application's source repository, or return it if it already exists.

    Safe to call more than once. No Git credentials are returned; the platform holds them.
    """
    app = client.call("POST", f"/v1/apps/{app_id}/repository")
    return {"app_id": app["id"], "repository": app["repo"], "url": app["url"]}


@server.tool(annotations=_writes("Deploy the application"))
def deploy_app(app_id: str, git_ref: str = "main", idempotency_key: str | None = None) -> dict:
    """Deploy the application's current source.

    Returns immediately with a deployment id. Builds take minutes; poll deployment_status
    rather than waiting. Pass the same idempotency_key when retrying so a retry does not
    start a second deployment.
    """
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    job = client.call(
        "POST", f"/v1/apps/{app_id}/deployments", json={"git_ref": git_ref}, headers=headers
    )
    return {
        "deployment_id": job["id"],
        "state": job["state"],
        "requested_ref": job["requested_ref"],
        "next_step": "call deployment_status with this deployment_id to follow progress",
    }


@server.tool(annotations=_reads("Check deployment progress"))
def deployment_status(deployment_id: str) -> dict:
    """Check how a deployment is going, including why it failed if it did."""
    job = client.call("GET", f"/v1/deployments/{deployment_id}")
    events = client.call("GET", f"/v1/deployments/{deployment_id}/events")
    finished = job["state"] in ("HEALTHY", "FAILED", "ROLLED_BACK")
    return {
        "deployment_id": job["id"],
        "state": job["state"],
        "finished": finished,
        "requested_ref": job["requested_ref"],
        "commit": job.get("commit_sha"),
        "failure_reason": job.get("failure_message"),
        "failure_code": job.get("failure_code"),
        "timeline": [
            {"step": e["state"], "detail": e.get("message")} for e in events
        ],
    }


@server.tool(annotations=_reads("Read application logs"))
def get_logs(app_id: str, lines: int = 100) -> dict:
    """Read recent output from the running application.

    Application logs only. Platform and infrastructure logs are not available here.
    """
    result = client.call("GET", f"/v1/apps/{app_id}/logs?lines={max(1, min(lines, 1000))}")
    return {"release": result["release"], "logs": client.redact(result["logs"])}


@server.tool(annotations=_writes("Roll back to the previous release"))
def rollback(app_id: str) -> dict:
    """Return the application to its previous working release.

    Nothing is rebuilt; the exact previous image is put back. Returns a deployment id to
    follow with deployment_status.
    """
    job = client.call("POST", f"/v1/apps/{app_id}/rollback")
    return {
        "deployment_id": job["id"],
        "state": job["state"],
        "rolling_back_to_commit": job.get("commit_sha"),
    }


@server.tool(annotations=_writes("Decommission an application", destructive=True))
def delete_app(app_id: str, confirm_slug: str) -> dict:
    """Permanently take an application out of service.

    Destructive and not undone by redeploying. Requires the application's slug in
    confirm_slug, which you should obtain from the user rather than guess, and permission
    to administer the application.
    """
    app = client.call("DELETE", f"/v1/apps/{app_id}?confirm={confirm_slug}")
    return {"app_id": app["id"], "status": app["status"], "url_no_longer_served": app["url"]}


@server.tool(annotations=_reads("List applications"))
def list_apps() -> list[dict]:
    """List the applications you are allowed to see."""
    return [_app_summary(a) for a in client.call("GET", "/v1/apps")]
