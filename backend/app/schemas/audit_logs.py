from datetime import datetime, timezone
from typing import Any
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_serializer


class AuditCleanup(BaseModel):
    model_config = ConfigDict(extra='forbid')
    dry_run: StrictBool = True
    limit: int = Field(100, ge=1, le=100, strict=True)


class AuditView(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: int
    user_id: int | None
    category: str
    action: str
    target_type: str | None
    target_id: str | None
    status: str
    created_at: datetime | None
    request_id: str | None
    retention_class: str
    expires_at: datetime | None
    is_held: bool
    before_data: dict[str, Any] | None
    after_data: dict[str, Any] | None
    reason: str | None

    @field_serializer('created_at', 'expires_at')
    def utc_time(self, value):
        if value is None:
            return None
        value = value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return value.isoformat().replace('+00:00', 'Z')


class AuditPage(BaseModel):
    items: list[AuditView]
    total: int
    page: int
    limit: int


class AuditCleanupResult(BaseModel):
    dry_run: bool
    candidates: int
    deleted: int
