"""Request and response shapes. Anything not listed here cannot be set by a caller."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from runtime.adapters.docker_adapter import MAX_CPU, MAX_MEMORY_MB


class CreateApp(BaseModel):
    name: str = Field(min_length=3, max_length=60)
    team: str = Field(min_length=1, max_length=60)
    # Requested resources. The server caps these again; see runtime adapter validate().
    cpu: float = Field(default=0.5, gt=0, le=MAX_CPU)
    memory_mb: int = Field(default=512, gt=0, le=MAX_MEMORY_MB)
    health_path: str = Field(default="/health", pattern=r"^/")
    port: int = Field(default=8080, ge=1, le=65535)
    access_groups: list[str] = Field(default_factory=list, max_length=20)


class AppOut(BaseModel):
    id: str
    slug: str
    name: str
    hostname: str
    url: str
    repo: str | None
    status: str
    cpu: float
    memory_mb: int
    health_path: str
    port: int
    current_release: str | None = None
    created_at: datetime


class CreateDeployment(BaseModel):
    git_ref: str = Field(default="main", min_length=1, max_length=200)


class DeploymentOut(BaseModel):
    id: str
    app_id: str
    kind: str
    state: str
    requested_ref: str
    commit_sha: str | None
    image_digest: str | None
    failure_code: str | None
    failure_message: str | None
    created_at: datetime
    updated_at: datetime


class DeploymentEventOut(BaseModel):
    seq: int
    state: str
    message: str | None
    created_at: datetime
