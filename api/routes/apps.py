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
from runtime.adapters.docker_adapter import PolicyError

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


@router.delete("/apps/{app_id}", response_model=AppOut)
def decommission_app(app_id: str, caller: Caller, conn: Tx, req_id: ReqId, confirm: str = ""):
    """Take an application out of service.

    Destructive, so it needs app-admin and an explicit confirmation of the slug. The API
    does not touch the runtime; the deploy worker notices the status change and retires
    the container and its route.
    """
    row = svc.get(conn, app_id)
    try:
        access.require(conn, caller, app_id, "app-admin")
    except Forbidden as exc:
        audit.record_denial(
            actor=caller.subject, action="app.decommission", target=app_id,
            result="DENIED", request_id=req_id, detail={"reason": str(exc)},
        )
        raise

    if confirm != row["slug"]:
        audit.record_denial(
            actor=caller.subject, action="app.decommission", target=app_id,
            result="DENIED", request_id=req_id, detail={"reason": "confirmation mismatch"},
        )
        # A wrong confirmation is a mistake, not a permissions problem. Saying so plainly
        # keeps the user from thinking they need access they already have.
        raise PolicyError(
            f"confirmation required: pass confirm={row['slug']!r} to decommission this app"
        )

    conn.execute("update apps set status = 'DECOMMISSIONED' where id = %s", (app_id,))
    audit.record(
        conn, actor=caller.subject, action="app.decommission", target=app_id,
        result="ALLOWED", request_id=req_id, detail={"slug": row["slug"]},
    )
    return svc.to_out(svc.get(conn, app_id))
