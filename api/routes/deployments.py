"""Deployment endpoints.

Creating a deployment returns immediately with a job id. Stage C and D add the workers
that pick the job up; nothing here waits on a build.
"""

from __future__ import annotations

from fastapi import APIRouter, Header

from api import audit
from api.auth import Forbidden
from api.deps import Caller, ReqId, Tx
from api.models import CreateDeployment, DeploymentEventOut, DeploymentOut
from api.services import access
from api.services import apps as apps_svc
from api.services import deployments as svc
from api.services import releases as releases_svc
from runtime.adapters import docker_runtime as runtime

router = APIRouter(tags=["deployments"])


@router.post("/apps/{app_id}/deployments", response_model=DeploymentOut, status_code=202)
def create_deployment(
    app_id: str,
    body: CreateDeployment,
    caller: Caller,
    conn: Tx,
    req_id: ReqId,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    apps_svc.get(conn, app_id)  # 404 before 403 leaks nothing: viewer check follows
    try:
        access.require(conn, caller, app_id, "deployer")
    except Forbidden as exc:
        audit.record_denial(
            actor=caller.subject, action="deployment.create", target=app_id,
            result="DENIED", request_id=req_id, detail={"reason": str(exc)},
        )
        raise

    user_id = apps_svc.ensure_user(conn, caller)
    created = svc.create(
        conn, user_id, app_id, body.git_ref, idempotency_key=idempotency_key
    )
    audit.record(
        conn, actor=caller.subject, action="deployment.create", target=created.id,
        result="ALLOWED", request_id=req_id,
        detail={"app_id": app_id, "requested_ref": body.git_ref},
    )
    return created


@router.get("/apps/{app_id}/deployments", response_model=list[DeploymentOut])
def list_deployments(app_id: str, caller: Caller, conn: Tx, limit: int = 20):
    apps_svc.get(conn, app_id)
    access.require(conn, caller, app_id, "viewer")
    rows = conn.execute(
        "select * from deployments where app_id = %s order by created_at desc limit %s",
        (app_id, min(limit, 100)),
    ).fetchall()
    return [svc.to_out(r) for r in rows]


@router.get("/deployments/{deployment_id}", response_model=DeploymentOut)
def get_deployment(deployment_id: str, caller: Caller, conn: Tx):
    row = svc.get(conn, deployment_id)
    access.require(conn, caller, str(row["app_id"]), "viewer")
    return svc.to_out(row)


@router.get("/deployments/{deployment_id}/events", response_model=list[DeploymentEventOut])
def get_events(deployment_id: str, caller: Caller, conn: Tx):
    row = svc.get(conn, deployment_id)
    access.require(conn, caller, str(row["app_id"]), "viewer")
    return svc.events(conn, deployment_id)


@router.post("/apps/{app_id}/rollback", response_model=DeploymentOut, status_code=202)
def rollback(app_id: str, caller: Caller, conn: Tx, req_id: ReqId):
    """Re-promote the previous healthy release. Nothing is rebuilt."""
    apps_svc.get(conn, app_id)
    try:
        access.require(conn, caller, app_id, "deployer")
    except Forbidden as exc:
        audit.record_denial(
            actor=caller.subject, action="deployment.rollback", target=app_id,
            result="DENIED", request_id=req_id, detail={"reason": str(exc)},
        )
        raise

    target = releases_svc.previous(conn, app_id)
    if target is None:
        raise LookupError("this application has no previous healthy release to roll back to")

    user_id = apps_svc.ensure_user(conn, caller)
    created = svc.create(
        conn, user_id, app_id, target["commit_sha"] or "rollback", kind="ROLLBACK"
    )
    # A rollback re-promotes an exact digest; it never resolves a ref or builds.
    conn.execute(
        "update deployments set image_digest = %s, commit_sha = %s, rollback_to_release = %s"
        " where id = %s",
        (target["image_digest"], target["commit_sha"], target["id"], created.id),
    )
    audit.record(
        conn, actor=caller.subject, action="deployment.rollback", target=created.id,
        result="ALLOWED", request_id=req_id,
        detail={"app_id": app_id, "to_digest": target["image_digest"]},
    )
    return svc.to_out(svc.get(conn, created.id))


@router.get("/apps/{app_id}/logs")
def app_logs(app_id: str, caller: Caller, conn: Tx, lines: int = 200):
    """Bounded logs from the running release. Infrastructure logs are not exposed."""
    apps_svc.get(conn, app_id)
    access.require(conn, caller, app_id, "viewer")
    live = releases_svc.current(conn, app_id)
    if live is None or not live["container_name"]:
        raise LookupError("this application has no running release")
    return {
        "release": str(live["id"]),
        "image_digest": live["image_digest"],
        "logs": runtime.logs(live["container_name"], lines=min(lines, 1000)),
    }
