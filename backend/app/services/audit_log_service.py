"""Atomic audit writes, retention and redacted Admin queries."""
from datetime import datetime, timezone
from fastapi import HTTPException
from sqlalchemy import select, func, true
from sqlalchemy.orm import aliased
from app.models.audit_log import AuditLog
from app.schemas.audit_logs import AuditView
from app.services.audit_retention import retention, cleanup_eligible, utc
import re
from app.services.maintenance_service import protected

SAFE_KEYS = {"role_id", "is_active", "status", "application_id", "changed_fields",
    "price", "stock", "total", "currency", "items", "stock_deducted", "stock_returned",
    "stock_returned_at", "shipped_at", "item_ids", "shipped_item_ids", "seller_id",
    "cancellation_id", "cancellation_status", "decision", "returned", "product_id", "quantity", "order_item_id",
    "count", "layout_hash", "image_ids", "cleanup_candidates",
    "image_id", "size_bytes", "attempts", "generation", "method", "route", "status_code",
    "page", "limit", "result_count", "filter_fields", "dry_run", "deleted_count"}


def safe_data(value, _depth=0):
    if not isinstance(value, dict) or _depth >= 6:
        return None
    def clean(key, v):
        if isinstance(v, dict):
            return safe_data(v, _depth + 1)
        if isinstance(v, (list, tuple)):
            if _depth >= 5:
                return []
            result = []
            for x in v[:100]:
                cleaned = safe_data({key: x}, _depth + 1).get(key)
                if cleaned is not None:
                    result.append(cleaned)
            return result
        if isinstance(v, (int, float, bool)) or v is None:
            return v
        text = str(v)
        if key in {"price", "total"} and re.fullmatch(r"\d{1,12}(\.\d{1,4})?", text):
            return text
        if key == "layout_hash" and re.fullmatch(r"[a-f0-9]{64}", text):
            return text
        if key in {"stock_returned_at", "shipped_at"} and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?", text):
            return text
        if key in {"image_id", "image_ids", "cleanup_candidates"} and re.fullmatch(r"[a-f0-9-]{36}", text):
            return text
        if key == "route" and re.fullmatch(r"/[a-z_/{\}0-9-]*|unmatched", text):
            return text
        allowed = {"SUCCESS", "FAIL", "FAILED", "DENIED", "pending", "approved", "rejected",
                   "待付款", "已付款", "待出貨", "已出貨", "已完成", "已取消", "TWD",
                   "GET", "POST", "PATCH", "PUT", "DELETE", "HEAD", "OPTIONS", "closed_by_admin"}
        if key in {"changed_fields", "filter_fields"}:
            allowed |= {"username", "email", "phone", "address", "category", "action", "user_id",
                        "target_type", "target_id", "status", "request_id", "since", "until"}
        return text if text in allowed else None
    return {k: clean(k, v) for k, v in value.items() if k in SAFE_KEYS}


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def safe_reason(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        return None
    # Preserve the approved business explanation, not recognisable credentials
    # or explicitly labelled personal fields accidentally copied into it.
    value = re.sub(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[REDACTED]', value)
    value = re.sub(r'\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}', '[REDACTED]', value)
    return re.sub(r'(?i)(?:password(?:_hash)?|access_token|refresh_token|cookie|'
        r'recipient_(?:name|phone|address)|phone|address|email|收件姓名|收件電話|收件地址|電話|地址)'
        r'\s*[:=：]\s*[^\n;,；]+', '[REDACTED]', value)[:500]


async def record_required_action(db, request, *, user_id, action, target_id, before_data=None,
                                 after_data=None, status="SUCCESS", category="ACCOUNT", target_type="USER", reason=None):
    at = now()
    label, expiry = retention(category, action, at)
    if reason is not None and (category != 'ORDER' or action != 'SPECIAL_CANCEL'
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Unsupported audit reason')
    db.add(AuditLog(user_id=user_id, category=category, action=action, target_type=target_type,
        target_id=str(target_id) if target_id is not None else None, status=status,
        before_data=safe_data(before_data), after_data=safe_data(after_data), reason=safe_reason(reason),
        request_id=getattr(request.state, "request_id", None), created_at=at,
        retention_class=label, expires_at=expiry, is_held=False))
    await db.flush()


async def log_action(db, background_tasks, request, *, user_id, category, action, target_id=None,
                     before_data=None, after_data=None):
    # 同交易寫入；錯誤向上傳遞，主異動回滾後可重送，不依賴易遺失的背景任務。
    await record_required_action(db, request, user_id=user_id, category=category, action=action,
        target_type=category, target_id=target_id, before_data=before_data, after_data=after_data)


async def record_sensitive_read(db, request, actor, target_type, target_id=None, metadata=None):
    try:
        await lock_admin(db, request, actor)
        await record_required_action(db, request, user_id=actor.user_id, category="SENSITIVE_READ",
            action="READ", target_type=target_type, target_id=target_id, after_data=metadata)
        await db.commit()
    except HTTPException:
        if not await rollback_audit(db):
            raise audit_error(503, 'AUDIT_UNAVAILABLE') from None
        raise
    except Exception:
        await rollback_audit(db)
        raise audit_error(503, 'AUDIT_UNAVAILABLE') from None


def audit_error(status, code):
    messages = {'AUDIT_UNAVAILABLE': '必要審計暫時無法可靠保存，請稍後再試',
        'CLEANUP_NOT_ENABLED': '實際審計清理尚未啟用', 'INVALID_INPUT': '輸入欄位不符合要求'}
    exc = HTTPException(status_code=status, detail=messages[code])
    exc.audit_code = code
    return exc


async def rollback_audit(db):
    try:
        await db.rollback()
        return True
    except Exception:
        try:
            await db.invalidate()
        except Exception:
            pass
        import logging
        logging.getLogger(__name__).error('AUDIT_ROLLBACK_UNCONFIRMED')
        return False


async def lock_admin(db, request, actor):
    from app.models.users import Users
    current = (await db.execute(select(Users).where(Users.user_id == actor.user_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if not current or not current.is_active or current.role_id != 1 or current.token_version != request.state.auth_version:
        raise HTTPException(status_code=403, detail="Admin 權限已變更")


    from app.core.jwt import verify_session
    await verify_session(db, {"sid": request.state.auth_session_id, "sub": str(current.user_id)}, for_update=True)


def public_audit(row):
    def label(value):
        return value if value and re.fullmatch(r"[A-Z_]{1,100}", value) else None
    target = row.target_id if row.target_id and re.fullmatch(r"\d{1,20}|[a-f0-9-]{36}", row.target_id) else None
    trace = row.request_id if row.request_id and re.fullmatch(r"[a-f0-9-]{36}", row.request_id) else None
    return dict(id=row.id, user_id=row.user_id, category=label(row.category), action=label(row.action),
        target_type=label(row.target_type), target_id=target, status=label(row.status),
        before_data=safe_data(row.before_data), after_data=safe_data(row.after_data),
        request_id=trace, created_at=utc(row.created_at), retention_class=label(row.retention_class),
        expires_at=utc(row.expires_at), is_held=row.is_held,
        reason=safe_reason(row.reason) if row.category == 'ORDER' and row.action == 'SPECIAL_CANCEL' else None)


async def query_audit(db, request, actor, *, page, limit, category=None, action=None, user_id=None,
                      target_type=None, target_id=None, status=None, request_id=None, since=None, until=None):
    if since and until and since > until:
        raise audit_error(422, 'INVALID_INPUT')
    filters = []
    provided = []
    for key, value in dict(category=category, action=action, user_id=user_id, target_type=target_type,
                           target_id=target_id, status=status, request_id=request_id).items():
        if value is not None:
            filters.append(getattr(AuditLog, key) == value)
            provided.append(key)
    if since:
        filters.append(AuditLog.created_at >= since)
        provided.append("since")
    if until:
        filters.append(AuditLog.created_at <= until)
        provided.append("until")
    try:
        await lock_admin(db, request, actor)
        # One statement gives count and page the same snapshot even under READ
        # COMMITTED. The outer join retains total when a page has no items.
        count = select(func.count().label('total')).select_from(AuditLog).where(*filters).subquery()
        selected = aliased(AuditLog, select(AuditLog).where(*filters).order_by(AuditLog.id.desc())
            .offset((page-1)*limit).limit(limit).subquery())
        pairs = (await db.execute(select(selected, count.c.total).select_from(count)
            .outerjoin(selected, true()).order_by(selected.id.desc())
            .execution_options(populate_existing=True))).all()
        rows = [row for row, _ in pairs if row is not None]
        result = {'items': [AuditView.model_validate(public_audit(row)).model_dump(mode='json') for row in rows],
            'total': pairs[0][1], 'page': page, 'limit': limit}
        await record_required_action(db, request, user_id=actor.user_id, category='SENSITIVE_READ',
            action='ADMIN_AUDIT_READ', target_type='AUDIT_LOG', target_id=None,
            after_data={'page': page, 'limit': limit, 'result_count': len(rows), 'filter_fields': provided})
        await db.commit()
        return result
    except HTTPException:
        if not await rollback_audit(db):
            raise audit_error(503, 'AUDIT_UNAVAILABLE') from None
        raise
    except Exception:
        await rollback_audit(db)
        raise audit_error(503, 'AUDIT_UNAVAILABLE') from None


@protected
async def cleanup_audit(db, request, actor, *, dry_run=True, limit=100):
    from app.core.config import settings
    if not dry_run and not getattr(settings, "AUDIT_DELETE_ENABLED", False):
        raise audit_error(403, 'CLEANUP_NOT_ENABLED')
    try:
        await lock_admin(db, request, actor)
        at = now()
        conditions = (AuditLog.is_held.is_(False),
            AuditLog.created_at.is_not(None), AuditLog.created_at <= at,
            AuditLog.expires_at.is_not(None), AuditLog.expires_at <= at,
            AuditLog.retention_class.in_(["HIGH_RISK", "BUSINESS", "SECURITY", "SENSITIVE_READ"]))
        # Page past protected legacy records instead of letting them permanently
        # occupy the deletion limit. Snapshot reads are hints only; lock and
        # revalidate each eligible row before authorizing deletion. A fixed upper
        # ID prevents concurrent inserts from extending this batch indefinitely.
        ceiling = (await db.execute(select(func.max(AuditLog.id)).where(*conditions))).scalar_one()
        rows, after_id = [], 0
        while ceiling is not None and after_id < ceiling and len(rows) < limit:
            hints = (await db.execute(select(AuditLog).where(*conditions,
                AuditLog.id > after_id, AuditLog.id <= ceiling).order_by(AuditLog.id)
                .limit(100).execution_options(populate_existing=True))).scalars().all()
            if not hints:
                break
            after_id = hints[-1].id
            for hint in hints:
                if not cleanup_eligible(hint, at):
                    continue
                current = (await db.execute(select(AuditLog).where(AuditLog.id == hint.id)
                    .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
                if current is not None and cleanup_eligible(current, at):
                    rows.append(current)
                    if len(rows) == limit:
                        break
        count = len(rows)
        if not dry_run:
            for row in rows:
                await db.delete(row)
        await record_required_action(db, request, user_id=actor.user_id, category="AUDIT",
            action="RETENTION_CLEANUP", target_type="AUDIT_LOG", target_id=None,
            after_data={"dry_run":dry_run, "count":count, "deleted_count":0 if dry_run else count})
        await db.commit()
        return {"dry_run":dry_run, "candidates":count, "deleted":0 if dry_run else count}
    except HTTPException:
        if not await rollback_audit(db):
            raise audit_error(503, 'AUDIT_UNAVAILABLE') from None
        raise
    except Exception:
        await rollback_audit(db)
        raise audit_error(503, 'AUDIT_UNAVAILABLE') from None
