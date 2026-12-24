from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.base import get_db
from app.dependencies import has_permission
from app.services.audit_log_service import query_audit, cleanup_audit, audit_error
from app.schemas.audit_logs import AuditCleanup as CleanupRequest, AuditPage, AuditCleanupResult
from app.core.rate_limit import limiter

router = APIRouter()


async def validate_input(request, allowed):
    keys = list(request.query_params)
    if set(keys) - allowed or any(len(request.query_params.getlist(key)) != 1 for key in keys):
        raise audit_error(422, 'INVALID_INPUT')
    if request.method == 'GET' and await request.body():
        raise audit_error(422, 'INVALID_INPUT')


@router.get("", response_model=AuditPage)
@limiter.limit("30/minute")
async def list_audit(request: Request, page: int = Query(1, ge=1), limit: int = Query(25, ge=1, le=100),
                     category: str | None = Query(None, max_length=50), action: str | None = Query(None, max_length=100),
                     user_id: int | None = Query(None, gt=0), target_type: str | None = Query(None, max_length=50),
                     target_id: str | None = Query(None, max_length=100), status: str | None = Query(None, max_length=20),
                     request_id: str | None = Query(None, max_length=100), since: datetime | None = None,
                     until: datetime | None = None, db: AsyncSession = Depends(get_db),
                     actor=Depends(has_permission([1]))):
    await validate_input(request, {'page', 'limit', 'category', 'action', 'user_id', 'target_type',
        'target_id', 'status', 'request_id', 'since', 'until'})
    def utc(value):
        if value is not None and value.tzinfo is None:
            raise audit_error(422, 'INVALID_INPUT')
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value else value
    return await query_audit(db, request, actor, page=page, limit=limit, category=category, action=action,
        user_id=user_id, target_type=target_type, target_id=target_id, status=status, request_id=request_id,
        since=utc(since), until=utc(until))


@router.post("/cleanup", response_model=AuditCleanupResult)
@limiter.limit("2/minute")
async def cleanup(request: Request, data: CleanupRequest, db: AsyncSession = Depends(get_db),
                  actor=Depends(has_permission([1]))):
    await validate_input(request, set())
    return await cleanup_audit(db, request, actor, dry_run=data.dry_run, limit=data.limit)
