"""Platform API. The system of record and the only place policy is decided.

MCP, a future web portal and a future CLI all talk to this. None of them may bypass it,
and none of them talk to Docker.
"""

from __future__ import annotations

import contextlib
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from api import db
from api.auth import AuthError, Forbidden, verifier_from_env
from api.routes import apps as apps_routes
from api.routes import deployments as deployments_routes
from api.routes import internal as internal_routes
from api.services.deployments import DuplicateInFlight
from api.state import InvalidTransition
from runtime.adapters.docker_adapter import PolicyError
from workers.builder.github import SourceError


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.verifier = verifier_from_env()
    db.pool()
    yield
    db.close_pool()


def create_app() -> FastAPI:
    app = FastAPI(title="Internal PaaS", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def correlate(request: Request, call_next):
        request.state.request_id = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        return response

    def problem(status: int, code: str, detail: str, request: Request) -> JSONResponse:
        return JSONResponse(
            status_code=status,
            content={
                "error": code,
                "detail": detail,
                "request_id": getattr(request.state, "request_id", None),
            },
        )

    @app.exception_handler(AuthError)
    async def _auth(request: Request, exc: AuthError):
        return problem(401, "unauthenticated", str(exc), request)

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        return problem(403, "forbidden", str(exc), request)

    @app.exception_handler(LookupError)
    async def _missing(request: Request, exc: LookupError):
        return problem(404, "not_found", str(exc), request)

    @app.exception_handler(DuplicateInFlight)
    async def _busy(request: Request, exc: DuplicateInFlight):
        return problem(409, "deployment_in_flight", str(exc), request)

    @app.exception_handler(InvalidTransition)
    async def _transition(request: Request, exc: InvalidTransition):
        return problem(409, "invalid_transition", str(exc), request)

    @app.exception_handler(SourceError)
    async def _source(request: Request, exc: SourceError):
        # Git-side problems are the user's or the platform's configuration, not a crash.
        return problem(502, "source_unavailable", str(exc), request)

    @app.exception_handler(PolicyError)
    async def _policy(request: Request, exc: PolicyError):
        return problem(422, "policy_violation", str(exc), request)

    @app.get("/healthz")
    def healthz():
        with db.pool().connection() as conn:
            conn.execute("select 1")
        return {"status": "ok"}

    app.include_router(internal_routes.router)
    app.include_router(apps_routes.router, prefix="/v1")
    app.include_router(deployments_routes.router, prefix="/v1")
    return app


application = create_app()
