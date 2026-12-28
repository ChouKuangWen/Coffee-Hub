"""分批且可接續的收件資料清理；呼叫端必須提供獨立 Session。"""
import logging
from datetime import datetime, timezone
from uuid import UUID
from sqlalchemy import select, update
from sqlalchemy.orm import lazyload
from app.models.orders import Orders
from app.services.recipient_lifecycle import cleanup_status, utc
from app.services.audit_log_service import record_required_action, rollback_audit
from app.services.maintenance_service import protected


class RecipientCleanupFailed(Exception):
    """只使用固定錯誤碼；呼叫端不得印出原始資料庫例外。"""


@protected
async def cleanup_recipients(db, request, *, after_id, through_id, limit=100,
                             scan_limit=1000, dry_run=True, at=None):
    if (type(after_id) is not int or type(through_id) is not int
            or not 0 <= after_id < through_id <= 2147483647
            or type(limit) is not int or not 1 <= limit <= 100
            or type(scan_limit) is not int or not limit <= scan_limit <= 1000
            or type(dry_run) is not bool):
        raise ValueError('INVALID_CLEANUP_SCOPE')
    UUID(request.state.request_id)
    at = utc(at or datetime.now(timezone.utc))
    result = dict(dry_run=dry_run, scanned=0, candidates=0, cleared=0,
                  next_after_id=after_id, has_more=True, anomalies=[],
                  operation_id=request.state.request_id)
    try:
        # 只掃描明確核准的 ID 範圍，並限制每次掃描量；遇到大量異常舊單也能停止，
        # 由呼叫端從 next_after_id 接續。已清理資料也納入游標，
        # 避免先過濾再 LIMIT，導致資料庫仍需掃過大量舊資料。
        ids = (await db.execute(select(Orders.order_id).where(
            Orders.order_id > after_id, Orders.order_id <= through_id).order_by(Orders.order_id)
            .limit(scan_limit))).scalars().all()
        for order_id in ids:
            row = (await db.execute(select(Orders).options(lazyload('*')).where(
                Orders.order_id == order_id).with_for_update()
                .execution_options(populate_existing=True))).scalar_one_or_none()
            result['scanned'] += 1
            result['next_after_id'] = order_id
            if row is None:
                continue
            status = cleanup_status(row, at)
            if status.endswith('REVIEW_REQUIRED'):
                result['anomalies'].append({'order_id': order_id, 'code': status})
            if status != 'ELIGIBLE':
                continue
            result['candidates'] += 1
            if not dry_run:
                # 明確保留原時間，避免 ORM 的 onupdate 自動更新；
                # 收件資料清理不代表訂單業務狀態改變。
                await db.execute(update(Orders).where(Orders.order_id == order_id).values(
                    recipient_name=None, recipient_phone=None, recipient_address=None,
                    recipient_cleared_at=at, status_updated_at=Orders.status_updated_at)
                    .execution_options(synchronize_session=False))
                await record_required_action(db, request, user_id=None, category='ORDER',
                    action='RECIPIENT_CLEANUP', target_type='ORDER', target_id=order_id,
                    after_data={'count': 3})
            if result['candidates'] == limit:
                break
        if not ids or (result['scanned'] == len(ids) and len(ids) < scan_limit):
            result['next_after_id'] = through_id
        result['has_more'] = result['next_after_id'] < through_id
        if dry_run:
            result['preview_next_after_id'] = result['next_after_id']
            result['next_after_id'] = after_id
            if not await rollback_audit(db):
                raise RecipientCleanupFailed('RECIPIENT_CLEANUP_FAILED')
        else:
            await db.commit()
            result['cleared'] = result['candidates']
        return result
    except Exception:
        await rollback_audit(db)
        logging.getLogger(__name__).error('RECIPIENT_CLEANUP_FAILED operation_id=%s', request.state.request_id)
        raise RecipientCleanupFailed('RECIPIENT_CLEANUP_FAILED') from None
