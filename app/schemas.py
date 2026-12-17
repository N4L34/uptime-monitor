from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, HttpUrl, Field


TargetName = Annotated[str, Field(min_length=1, max_length=200)]
TargetIntervalSeconds = Annotated[int, Field(ge=5, le=3600)]
TargetTimeoutMilliseconds = Annotated[int, Field(ge=200, le=30000)]


class TargetCreate(BaseModel):
    name: TargetName
    url: HttpUrl
    interval_sec: TargetIntervalSeconds = 30
    timeout_ms: TargetTimeoutMilliseconds = 3000
    enabled: bool = True

class TargetUpdate(BaseModel):
    name: TargetName | None = None
    url: HttpUrl | None = None
    interval_sec: TargetIntervalSeconds | None = None
    timeout_ms: TargetTimeoutMilliseconds | None = None
    enabled: bool | None = None

class TargetOut(BaseModel):
    id: int
    name: str
    url: str
    interval_sec: int
    timeout_ms: int
    enabled: bool
    created_at: datetime

class LastStatus(BaseModel):
    target_id: int
    ts: datetime
    ok: bool
    status_code: int | None = None
    latency_ms: int | None = None
    error: str | None = None
