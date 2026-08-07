"""Application endpoints."""

from __future__ import annotations

from fastapi import APIRouter

from api import audit
from api.auth import Forbidden
from api.deps import Caller, ReqId, Tx
from api.models import AppOut, CreateApp
from api.services import access
from api.services import apps as svc
from api.services import repository

router = APIRouter(tags=["apps"])


@router.post("/apps", response_model=AppOut, status_code=201)
def create_app(body: CreateApp, caller: Caller, conn: Tx, req_id: ReqId):
    try:
        created = svc.create(conn, caller, body)
    except Forbidden as exc:
        audit.record_denial(
            actor=caller.subject, action="app.create", target=body.name,
            result="DENIED", request_id=req_id, detail={"reason": str(exc)},
        )
        raise
    audit.record(
        conn, actor=caller.subject, action="app.create", target=created.slug,
        result="ALLOWED", request_id=req_id, detail={"team": body.team},
    )
    return created


@router.get("/apps", response_model=list[AppOut])
def list_apps(caller: Caller, conn: Tx):
    """Only apps the caller can actually see. Absence is indistinguishable from denial."""
    rows = conn.execute(
        "select a.* from apps a join app_access x on x.app_id = a.id"
        " where x.directory_group_id = any(%s) and a.status = 'ACTIVE'"
        " group by a.id order by a.created_at desc",
        (list(caller.groups),),
    ).fetchall()
    return [svc.to_out(r, svc.current_release_digest(conn, r["id"])) for r in rows]


@router.get("/apps/{app_id}", response_model=AppOut)
def get_app(app_id: str, caller: Caller, conn: Tx):
    row = svc.get(conn, app_id)
    access.require(conn, caller, app_id, "viewer")
    return svc.to_out(row, svc.current_release_digest(conn, app_id))


@router.post("/apps/{app_id}/repository", response_model=AppOut)
def provision_repository(app_id: str, caller: Caller, conn: Tx, req_id: ReqId):
    """Create or return the app's repository. Safe to call repeatedly."""
    row = svc.get(conn, app_id)
    try:
        access.require(conn, caller, app_id, "deployer")
    except Forbidden as exc:
        audit.record_denial(
            actor=caller.subject, action="repository.provision", target=app_id,
            result="DENIED", request_id=req_id, detail={"reason": str(exc)},
        )
        raise
    repo = repository.provision(conn, row)
    audit.record(
        conn, actor=caller.subject, action="repository.provision", target=app_id,
        result="ALLOWED", request_id=req_id, detail={"repo": repo},
    )
    return svc.to_out(svc.get(conn, app_id))
