"""Authorized read DTOs; never serialize live member/product relationships."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select, func
from sqlalchemy.orm import lazyload, load_only

from app.models.users import Users
from app.models.orders import Orders
from app.models.order_items import OrderItems
from app.models.order_cancellation import OrderCancellation
from app.schemas.orders import (CheckoutSummary, CheckoutLine, OrderDetail,
    LegacySalesView, RecipientView, CancellationRead)
from app.services.audit_log_service import record_required_action


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def error(status):
    return HTTPException(status_code=status, detail={401: '登入狀態已失效，請重新登入',
        403: '目前角色無權查詢', 404: '資料不存在或無法存取',
        503: '查閱審計暫時無法保存，請稍後再試'}[status])


async def validate_query(request, allowed):
    if set(request.query_params) - set(allowed) or await request.body():
        raise HTTPException(status_code=422, detail='不接受未定義參數或 Request Body')


async def lock_actor(db, request, identity):
    # Copy before populate_existing can refresh the same ORM identity instance.
    user_id, role_id = identity.user_id, identity.role_id
    actor = (await db.execute(select(Users).options(lazyload('*')).where(Users.user_id == user_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if (not actor or not actor.is_active or actor.role_id != role_id
            or actor.token_version != request.state.auth_version):
        raise error(401)
    if actor.role_id not in (1, 2, 3):
        raise error(403)
    from app.core.jwt import verify_session
    await verify_session(db, {'sid': request.state.auth_session_id, 'sub': str(user_id)}, for_update=True)
    return actor


async def lines(db, order_id, *, lock=True):
    statement = select(OrderItems).options(lazyload('*')).where(
        OrderItems.order_id == order_id).order_by(OrderItems.order_item_id)
    if lock:
        statement = statement.with_for_update()
    return (await db.execute(statement.execution_options(populate_existing=True))).scalars().all()


def line_view(item):
    return CheckoutLine(order_item_id=item.order_item_id, product_id=item.product_id,
        product_name=item.product_name, seller_id=item.seller_id, price=item.price,
        quantity=item.quantity, subtotal=item.price * item.quantity,
        shipped_at=item.shipped_at.replace(tzinfo=timezone.utc) if item.shipped_at else None)


async def pending(db, order_id, *, lock=True):
    statement = select(OrderCancellation).where(OrderCancellation.order_id == order_id,
        OrderCancellation.status == 'pending').order_by(OrderCancellation.cancellation_id).limit(1)
    if lock:
        statement = statement.with_for_update()
    return (await db.execute(statement.execution_options(populate_existing=True))).scalar_one_or_none()


def trusted_single(order, items):
    return bool(order.seller_id and items and all(i.seller_id == order.seller_id for i in items))


def summary(order, items, application, actor):
    legacy = not (trusted_single(order, items) and order.checkout_fingerprint_version and order.buyer_username)
    allowed = (actor.role_id in (2, 3) and not legacy and application is None
        and order.status in ('待付款', '已付款', '待出貨') and order.stock_deducted
        and order.stock_returned_at is None and all(i.quantity > 0 and i.shipped_at is None for i in items))
    return CheckoutSummary(order_id=order.order_id, status=order.status,
        created_at=order.created_at.replace(tzinfo=timezone.utc) if order.created_at and not legacy else order.created_at,
        buyer_username=order.buyer_username, total=order.total, legacy=legacy,
        allowed_actions=['request_cancellation'] if allowed else [])


def legacy_sales(order, items, actor):
    owned = [i for i in items if i.seller_id == actor.user_id]
    if not owned:
        raise error(404)
    return LegacySalesView(order_id=order.order_id, status=order.status, created_at=order.created_at,
        items=[line_view(i) for i in owned],
        seller_total=sum((i.price * i.quantity for i in owned), Decimal('0.00')), allowed_actions=[])


def recipient_view(order, sales):
    if order.recipient_cleared_at is not None:
        return 'cleared', False, None
    if (order.status in ('已取消', '已完成') and order.terminal_at is not None
            and now() >= order.terminal_at + timedelta(days=90)
            and not (order.recipient_hold and order.recipient_hold_ref)):
        return 'expired', False, None
    values = (order.recipient_name, order.recipient_phone, order.recipient_address)
    if any(v is None for v in values):
        return 'missing', False, None
    masked = sales and order.status in ('已取消', '已完成')
    return 'provided', bool(masked), RecipientView(name=values[0],
        phone='***' if masked else values[1], address='***' if masked else values[2])


async def rollback_read(db):
    try:
        await db.rollback()
        return True
    except Exception:
        # A disconnected connection must not replace the safe audit failure
        # with a raw cleanup exception or be reused for a later request.
        try:
            await db.invalidate()
        except Exception:
            pass
        return False


async def finish(db, request, actor, result, target_type=None, target_id=None):
    if target_type is None:
        if not await rollback_read(db):
            raise error(503)
        return result
    try:
        # Caller already locked and revalidated actor and the queried order.
        # This helper owns only this read transaction, never an enclosing write.
        await record_required_action(db, request, user_id=actor.user_id, category='SENSITIVE_READ',
            action='READ', target_type=target_type, target_id=target_id)
        await db.commit()
    except Exception:
        await rollback_read(db)
        raise error(503) from None
    return result


async def query_orders(db, request, identity, mode, page, limit, user_id=None):
    try:
        actor = await lock_actor(db, request, identity)
        if (mode == 'admin' and actor.role_id != 1) or (mode == 'sales' and actor.role_id != 2):
            raise error(403)
        if mode == 'buyer':
            if actor.role_id not in (2, 3):
                raise error(403)
            if actor.user_id != user_id:
                raise error(404)
        filters = []
        if mode == 'buyer':
            filters.append(Orders.user_id == actor.user_id)
        elif mode == 'sales':
            filters.append(select(OrderItems.order_item_id).where(OrderItems.order_id == Orders.order_id,
                OrderItems.seller_id == actor.user_id).exists())
        total = (await db.execute(select(func.count()).select_from(Orders).where(*filters))).scalar_one()
        # InnoDB REPEATABLE READ: COUNT, page, lines and pending all use the
        # same read view. Only current actor/Session authorization needs locks;
        # mixing a locking page read with snapshot COUNT admits later inserts.
        rows = (await db.execute(select(Orders).options(lazyload('*'), load_only(
            Orders.order_id, Orders.user_id, Orders.seller_id, Orders.buyer_username, Orders.total,
            Orders.status, Orders.created_at, Orders.checkout_fingerprint_version, Orders.stock_deducted,
            Orders.stock_returned_at)).where(*filters).order_by(Orders.created_at.desc(), Orders.order_id.desc())
            .offset((page-1)*limit).limit(limit)
            .execution_options(populate_existing=True))).scalars().all()
        views = []
        for row in rows:
            items = await lines(db, row.order_id, lock=False)
            if mode == 'sales' and not trusted_single(row, items):
                views.append(legacy_sales(row, items, actor))
            else:
                views.append(summary(row, items, await pending(db, row.order_id, lock=False), actor))
        return await finish(db, request, actor, dict(items=views, total=total, page=page, limit=limit))
    except Exception:
        await rollback_read(db)
        raise


async def authorized_order(db, actor, order_id, sales):
    if sales and actor.role_id != 2:
        raise error(403)
    condition = Orders.order_id == order_id
    if actor.role_id != 1:
        condition = condition & (select(OrderItems.order_item_id).where(
            OrderItems.order_id == Orders.order_id, OrderItems.seller_id == actor.user_id).exists()
            if sales else Orders.user_id == actor.user_id)
    row = (await db.execute(select(Orders).options(lazyload('*')).where(condition)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if row is None:
        raise error(404)
    return row


async def query_detail(db, request, identity, order_id, sales=False):
    try:
        actor = await lock_actor(db, request, identity)
        row = await authorized_order(db, actor, order_id, sales)
        items = await lines(db, order_id)
        if sales and not trusted_single(row, items):
            return await finish(db, request, actor, legacy_sales(row, items, actor))
        state, masked, recipient = recipient_view(row, sales)
        application = await pending(db, order_id)
        result = OrderDetail(**summary(row, items, application, actor).model_dump(), seller_id=row.seller_id,
            items=[line_view(i) for i in items], recipient_state=state, recipient_masked=masked,
            recipient=recipient, pending_cancellation=CancellationRead.model_validate(application) if application else None)
        sensitive = recipient is not None and not masked and (sales or actor.role_id == 1)
        return await finish(db, request, actor, result, 'ORDER' if sensitive else None, order_id)
    except Exception:
        await rollback_read(db)
        raise


async def query_items(db, request, identity, *, item_id=None, order_id=None, sales=False):
    try:
        actor = await lock_actor(db, request, identity)
        if item_id is None and order_id is None:
            if actor.role_id != 1:
                raise error(403)
            rows = (await db.execute(select(OrderItems).options(lazyload('*'))
                .order_by(OrderItems.order_item_id))).scalars().all()
            return await finish(db, request, actor, [line_view(i) for i in rows], 'ORDER_ITEM')
        if item_id is not None:
            # A non-locking identifier lookup only; authorization is repeated on
            # the locked parent and line, so no relation is loaded or trusted.
            order_id = (await db.execute(select(OrderItems.order_id).where(
                OrderItems.order_item_id == item_id))).scalar_one_or_none()
            if order_id is None:
                raise error(404)
        if sales and actor.role_id != 2:
            raise error(403)
        if item_id is not None and actor.role_id == 2:
            owned = (await db.execute(select(Orders.user_id).where(Orders.order_id == order_id))).scalar_one_or_none()
            sales = owned != actor.user_id
        row = await authorized_order(db, actor, order_id, sales)
        rows = await lines(db, row.order_id)
        if sales:
            rows = [i for i in rows if i.seller_id == actor.user_id]
        if item_id is not None:
            rows = [i for i in rows if i.order_item_id == item_id]
            if not rows:
                raise error(404)
        views = [line_view(i) for i in rows]
        result = views[0] if item_id is not None else dict(items=views, total=len(views))
        return await finish(db, request, actor, result, 'ORDER_ITEM' if actor.role_id == 1 else None, item_id or order_id)
    except Exception:
        await rollback_read(db)
        raise
