"""模擬建單交易與訂單資料授權；不呼叫會自行提交的 CRUD。"""
import hmac
import re
from types import SimpleNamespace
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.exc import IntegrityError
from app.core.checkout_fingerprint import content_code
from app.models.stock_movement import StockMovement
from app.schemas.orders import CheckoutSummary, CheckoutLine, RecipientView, CheckoutDetail, CheckoutResult
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import lazyload
from app.core.config import settings
from app.models.users import Users
from app.models.products import Products
from app.models.cart_item import CartItem
from app.models.orders import Orders
from app.models.order_items import OrderItems
from app.models.order_cancellation import OrderCancellation
from app.schemas.orders import OrderRead, CancellationRead
from app.crud.orders import get_all_orders, get_orders_by_user, get_order_with_items
from app.services.audit_log_service import record_required_action


async def get_admin_orders_service(db, current_user):
    if current_user.role_id != 1:
        raise HTTPException(status_code=403, detail="僅限管理員")
    return await get_all_orders(db)


async def get_customer_orders_service(db, target_user_id, current_user):
    if current_user.role_id != 1 and current_user.user_id != target_user_id:
        raise HTTPException(status_code=403, detail="無權查看他人訂單")
    return await get_orders_by_user(db, target_user_id)


def _can_ship(order, seller_id, items):
    return (order.status == "待出貨" and order.stock_deducted and order.stock_returned_at is None
            and bool(items) and all(item.seller_id is not None for item in items)
            and any(item.seller_id == seller_id and item.shipped_at is None for item in items))


def seller_order_view(order, seller_id, all_items=None):
    all_items = order.order_items if all_items is None else all_items
    items = [item for item in all_items if item.seller_id == seller_id]
    if not items:
        raise HTTPException(status_code=403, detail="無權查看此訂單")
    return dict(order_id=order.order_id, status=order.status, status_label=order.status,
                created_at=order.created_at, can_ship=_can_ship(order, seller_id, all_items),
                seller_shipment_status="已出貨" if all(item.shipped_at is not None for item in items) else "未出貨",
                seller_total=sum((item.subtotal for item in items), Decimal("0.00")))


async def get_seller_orders_service(db, current_user):
    if current_user.role_id != 2:
        raise HTTPException(status_code=403, detail="僅限 Seller")
    from sqlalchemy.orm import selectinload
    result = await db.execute(select(Orders).where(Orders.order_id.in_(
        select(OrderItems.order_id).where(OrderItems.seller_id == current_user.user_id)))
        .options(selectinload(Orders.order_items)))
    return [seller_order_view(order, current_user.user_id) for order in result.scalars().all()]


async def get_authorized_order(db, order_id, current_user, sales=False):
    order = await get_order_with_items(db, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="訂單不存在")
    if sales:
        if current_user.role_id != 2:
            raise HTTPException(status_code=403, detail="僅限 Seller 銷售查詢")
        return seller_order_view(order, current_user.user_id)
    if current_user.role_id == 1 or order.user_id == current_user.user_id:
        return order
    if current_user.role_id == 2:
        return seller_order_view(order, current_user.user_id)
    raise HTTPException(status_code=403, detail="無權查看此訂單")


def _require_simulation():
    if not (getattr(settings, "ENABLE_SIMULATED_CHECKOUT", False)
            and getattr(settings, "APP_ENV", "") == "test"):
        raise HTTPException(status_code=403, detail="僅隔離測試環境可啟用模擬訂單異動")



def checkout_error(status, code, message):
    error = HTTPException(status_code=status, detail=message)
    error.checkout_code = code
    return error


async def _checkout_utc(db):
    bind = getattr(db, 'bind', None)
    if getattr(getattr(bind, 'dialect', None), 'name', None) == 'mysql':
        await db.execute(text("SET SESSION time_zone = '+00:00'"))


async def _lock_checkout_actor(db, request, identity):
    if identity.role_id not in (2, 3):
        raise checkout_error(403, 'ROLE_FORBIDDEN', 'Admin 不參與買家流程')
    actor = (await db.execute(select(Users).where(Users.user_id == identity.user_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if (not actor or not actor.is_active or actor.role_id != identity.role_id
            or actor.token_version != request.state.auth_version):
        raise checkout_error(401, 'AUTH_INVALID', '登入狀態已失效，請重新登入')
    from app.core.jwt import verify_session
    await verify_session(db, {'sid': request.state.auth_session_id, 'sub': str(actor.user_id)}, for_update=True)
    return actor


async def _checkout_existing(db, user_id, key):
    return (await db.execute(select(Orders).where(Orders.user_id == user_id, Orders.checkout_key == key)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()


def _verify_checkout_content(row, checkout):
    if not row.checkout_fingerprint_version:
        # Legacy item-only hashes cannot prove recipient equality.
        raise checkout_error(409, 'IDEMPOTENCY_CONFLICT', '舊請求無法確認內容一致，請查詢原訂單')
    try:
        expected = content_code(checkout, row.checkout_fingerprint_version)
    except ValueError:
        raise checkout_error(503, 'CHECKOUT_RESULT_UNKNOWN', '目前無法確認原請求內容，請稍後查詢') from None
    if not row.checkout_fingerprint or not hmac.compare_digest(expected, row.checkout_fingerprint):
        raise checkout_error(409, 'IDEMPOTENCY_CONFLICT', '相同請求鍵不可用於不同結帳內容')


async def _checkout_pending(db, order_id):
    return (await db.execute(select(OrderCancellation).where(OrderCancellation.order_id == order_id,
        OrderCancellation.status == 'pending').order_by(OrderCancellation.cancellation_id).limit(1)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()


def _checkout_summary(row, pending):
    legacy = not (row.checkout_fingerprint_version and row.seller_id and row.buyer_username)
    created = row.created_at
    if created is not None and not legacy:
        created = created.replace(tzinfo=timezone.utc)
    actions = ['request_cancellation'] if (not legacy and pending is None and row.stock_deducted
        and row.stock_returned_at is None and row.status in ('待付款', '已付款', '待出貨')) else []
    return CheckoutSummary(order_id=row.order_id, status=row.status, created_at=created,
        buyer_username=row.buyer_username, total=row.total, legacy=legacy, allowed_actions=actions)


async def _checkout_detail(db, row, replayed):
    lines = (await db.execute(select(OrderItems).options(lazyload('*'))
        .where(OrderItems.order_id == row.order_id).order_by(OrderItems.order_item_id)
        .with_for_update().execution_options(populate_existing=True))).scalars().all()
    pending = await _checkout_pending(db, row.order_id)
    state, recipient = 'missing', None
    if row.recipient_cleared_at is not None:
        state = 'cleared'
    elif (row.terminal_at is not None and row.status in ('已完成', '已取消')
          and _now() >= row.terminal_at + timedelta(days=90)
          and not (row.recipient_hold and row.recipient_hold_ref)):
        state = 'expired'
    elif all(value is not None for value in (row.recipient_name, row.recipient_phone, row.recipient_address)):
        state = 'provided'
        recipient = RecipientView(name=row.recipient_name, phone=row.recipient_phone, address=row.recipient_address)
    return CheckoutDetail(**_checkout_summary(row, pending).model_dump(), seller_id=row.seller_id,
        items=[CheckoutLine(order_item_id=i.order_item_id, product_id=i.product_id,
            product_name=i.product_name, seller_id=i.seller_id, price=i.price, quantity=i.quantity,
            subtotal=i.price*i.quantity, shipped_at=i.shipped_at.replace(tzinfo=timezone.utc) if i.shipped_at else None)
            for i in lines], recipient_state=state, recipient=recipient,
        pending_cancellation=CancellationRead.model_validate(pending) if pending else None, replayed=replayed)


async def _checkout_rollback(db):
    try:
        await db.rollback()
        return True
    except Exception:
        try:
            await db.invalidate()
        except Exception:
            pass
        return False


async def _recover_checkout(db, request, identity, checkout):
    # Start a new Transaction after rollback/invalidation. A healthy physical
    # connection may be reused by the pool; the failed Transaction is not reused.
    try:
        async with async_sessionmaker(db.bind, expire_on_commit=False)() as recovery:
            await _checkout_utc(recovery)
            actor = await _lock_checkout_actor(recovery, request, identity)
            row = await _checkout_existing(recovery, actor.user_id, str(checkout.checkout_key))
            if row is None:
                raise checkout_error(503, 'CHECKOUT_RESULT_UNKNOWN', '目前無法確認結帳結果，請稍後查詢原請求鍵')
            _verify_checkout_content(row, checkout)
            result = await _checkout_detail(recovery, row, True)
            await recovery.rollback()
            return result
    except HTTPException as exc:
        if exc.status_code in (401, 403, 409):
            raise
    except Exception:
        pass
    raise checkout_error(503, 'CHECKOUT_RESULT_UNKNOWN', '目前無法確認結帳結果，請稍後查詢原請求鍵')


def _mysql_error_number(exc):
    args = getattr(getattr(exc, 'orig', None), 'args', ())
    return args[0] if args else None


async def create_order_service(db, request, background_tasks, current_user, order):
    _require_simulation()
    identity = SimpleNamespace(user_id=current_user.user_id, role_id=current_user.role_id)
    key = str(order.checkout_key)
    committing = False
    try:
        await _checkout_utc(db)
        if identity.role_id not in (2, 3):
            raise checkout_error(403, 'ROLE_FORBIDDEN', 'Admin 不參與買家流程')
        selected = {item.cart_item_id: item.quantity for item in order.items}
        owner_ids = (await db.execute(select(Products.owner_id).join(CartItem,
            CartItem.product_id == Products.product_id).where(CartItem.cart_item_id.in_(selected),
            CartItem.user_id == identity.user_id))).scalars().all()
        users = {u.user_id: u for u in (await db.execute(select(Users).where(
            Users.user_id.in_(set(owner_ids) | {identity.user_id})).order_by(Users.user_id)
            .with_for_update().execution_options(populate_existing=True))).scalars().all()}
        actor = await _lock_checkout_actor(db, request, identity)
        existing = await _checkout_existing(db, actor.user_id, key)
        if existing is not None:
            _verify_checkout_content(existing, order)
            result = await _checkout_detail(db, existing, True)
            await db.rollback()  # Read-only replay; no second Commit or audit mutation.
            return result
        cart = (await db.execute(select(CartItem).options(lazyload(CartItem.product))
            .where(CartItem.user_id == actor.user_id, CartItem.cart_item_id.in_(selected))
            .order_by(CartItem.cart_item_id).with_for_update()
            .execution_options(populate_existing=True))).scalars().all()
        if len(cart) != len(selected) or any(i.quantity != selected[i.cart_item_id] for i in cart):
            raise checkout_error(409, 'CART_CHANGED', '購物車內容已變更，請重新確認')
        products = {p.product_id: p for p in (await db.execute(select(Products).options(lazyload(Products.owner))
            .where(Products.product_id.in_([i.product_id for i in cart])).order_by(Products.product_id)
            .with_for_update().execution_options(populate_existing=True))).scalars().all()}
        sellers = {p.owner_id for p in products.values()}
        if not products or len(products) != len(cart) or any(p.owner_id not in users for p in products.values()):
            raise checkout_error(409, 'CART_CHANGED', '商品資料已變更，請重新確認')
        if identity.user_id in sellers:
            raise checkout_error(403, 'SELF_PURCHASE_FORBIDDEN', '不得購買本人商品')
        if len(sellers) != 1:
            raise checkout_error(409, 'MIXED_SELLER_CHECKOUT', '每次只能結帳同一 Seller 的商品')
        seller_id = next(iter(sellers))
        if not users[seller_id].is_active or users[seller_id].role_id != 2 or any(not p.is_active for p in products.values()):
            raise checkout_error(409, 'CART_CHANGED', '商品已下架或賣家狀態已變更')
        total = Decimal('0.00')
        for item in cart:
            product = products[item.product_id]
            if product.stock < item.quantity:
                raise checkout_error(409, 'INSUFFICIENT_STOCK', '商品庫存不足')
            if not product.price.is_finite() or product.price <= 0:
                raise checkout_error(409, 'CART_CHANGED', '商品價格資料失效，請重新確認')
            total += product.price * item.quantity
        if total > Decimal('99999999.99'):
            raise checkout_error(422, 'INVALID_INPUT', '商品總額超過允許範圍')
        version = getattr(settings, 'CHECKOUT_HMAC_ACTIVE_VERSION', '')
        try:
            fingerprint = content_code(order, version)
        except ValueError:
            raise checkout_error(503, 'CHECKOUT_RESULT_UNKNOWN', '結帳目前無法處理，請稍後再試') from None
        at = _now()
        # Existing Orders timestamps have second precision. Return exactly what
        # MySQL will store, including on the first response before a replay.
        order_at = at.replace(microsecond=0)
        created = Orders(user_id=actor.user_id, seller_id=seller_id, buyer_username=actor.username,
            status='待出貨', total=total, checkout_key=key, checkout_fingerprint=fingerprint,
            checkout_fingerprint_version=version, recipient_name=order.recipient.name,
            recipient_phone=order.recipient.phone, recipient_address=order.recipient.address,
            created_at=order_at, status_updated_at=order_at, stock_deducted=True)
        db.add(created)
        await db.flush()
        for item in cart:
            product = products[item.product_id]
            line = OrderItems(order_id=created.order_id, product_id=product.product_id,
                product_name=product.name, seller_id=seller_id, price=product.price, quantity=item.quantity)
            db.add(line)
            await db.flush()
            db.add(StockMovement(order_id=created.order_id, order_item_id=line.order_item_id,
                product_id=product.product_id, kind='DEDUCT', quantity=item.quantity,
                actor_id=actor.user_id, created_at=at))
            product.stock -= item.quantity
            await db.delete(item)
        await record_required_action(db, request, user_id=actor.user_id, category='ORDER',
            target_type='ORDER', action='SIMULATED_CREATE', target_id=created.order_id,
            after_data={'total':str(total), 'currency':'TWD', 'items':len(cart), 'seller_id':seller_id})
        result = await _checkout_detail(db, created, False)
        committing = True
        await db.commit()
        return result
    except Exception as exc:
        rolled_back = await _checkout_rollback(db)
        number = _mysql_error_number(exc)
        if number in (1205, 1213) and rolled_back:
            raise checkout_error(503, 'TRANSACTION_RETRY', '本次交易已 Rollback，請以原請求鍵及內容再次操作') from None
        duplicate = (isinstance(exc, IntegrityError) and number == 1062 and
            re.search(r"['`](?:orders\.)?uq_orders_checkout['`]", str(exc.orig)) is not None)
        if committing or duplicate:
            return await _recover_checkout(db, request, identity, order)
        if not rolled_back:
            raise checkout_error(503, 'CHECKOUT_RESULT_UNKNOWN', '目前無法確認結帳結果，請稍後查詢') from None
        if isinstance(exc, HTTPException):
            raise
        raise checkout_error(500, 'CHECKOUT_FAILED', '模擬建單未完成，請保留請求鍵及追蹤碼') from None


async def get_checkout_result(db, request, current_user, key):
    identity = SimpleNamespace(user_id=current_user.user_id, role_id=current_user.role_id)
    try:
        await _checkout_utc(db)
        actor = await _lock_checkout_actor(db, request, identity)
        row = await _checkout_existing(db, actor.user_id, str(key))
        if row is None:
            raise checkout_error(404, 'CHECKOUT_RESULT_NOT_FOUND', '目前沒有可確認的結帳結果')
        pending = await _checkout_pending(db, row.order_id)
        result = CheckoutResult(checkout_key=key, order=_checkout_summary(row, pending))
        await db.rollback()
        return result
    except HTTPException:
        await _checkout_rollback(db)
        raise
    except Exception:
        await _checkout_rollback(db)
        raise checkout_error(503, 'CHECKOUT_RESULT_UNKNOWN', '目前無法確認結帳結果，請稍後查詢') from None


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Lifecycle writes use current reads, never the query service's list snapshot.
from app.services.order_query_service import lock_actor, lines, pending, trusted_single, summary
from app.schemas.orders import OrderStatus, SpecialCancelResult
from functools import wraps
import logging
from sqlalchemy.exc import DBAPIError

UNSHIPPED = (OrderStatus.PENDING.value, OrderStatus.PAID.value, OrderStatus.PENDING_SHIPMENT.value)


def lifecycle_error(status, code):
    messages = {
        'ROLE_FORBIDDEN': '目前角色無權執行此操作',
        'RESOURCE_NOT_FOUND': '資料不存在或無法存取',
        'INVALID_INPUT': '不接受未定義的輸入參數',
        'ORDER_STATE_CONFLICT': '目前訂單狀態不允許此操作',
        'CANCELLATION_PENDING': '訂單已有待審取消申請',
        'SELF_REVIEW_FORBIDDEN': '申請人不能審核自己的取消申請',
        'REVIEW_CONFLICT': '取消申請已被處理，請重新查詢',
        'STOCK_EVIDENCE_REQUIRED': '無法確認安全退庫存所需的扣減證據',
        'LEGACY_ORDER_RESTRICTED': '此舊訂單不適用一般取消流程',
        'TRANSACTION_RETRY': '本次交易已 Rollback，請重新確認訂單後再操作',
        'AUDIT_UNAVAILABLE': '無法可靠保存必要紀錄，請稍後再試',
    }
    exc = HTTPException(status_code=status, detail=messages[code])
    exc.lifecycle_code = code
    return exc


async def _lifecycle_diagnostic(db, request, user_id, order_id):
    # Independent transaction after rollback; never retain arbitrary exceptions/payloads.
    try:
        factory = async_sessionmaker(db.bind, expire_on_commit=False)
        async with factory() as diagnostic:
            await record_required_action(diagnostic, request, user_id=user_id, category='ORDER',
                target_type='ORDER', action='LIFECYCLE_FAILED', target_id=order_id, status='FAIL')
            await diagnostic.commit()
    except Exception:
        logging.getLogger(__name__).error('ORDER_LIFECYCLE_DIAGNOSTIC_UNAVAILABLE request_id=%s',
            getattr(request.state, 'request_id', None))


async def _rollback_lifecycle(db, request):
    rolled_back = await _checkout_rollback(db)
    if not rolled_back:
        # Invalidation is best-effort. Do not silently label cleanup confirmed
        # when the connection failed during rollback or invalidation.
        logging.getLogger(__name__).error('ORDER_LIFECYCLE_ROLLBACK_UNCONFIRMED request_id=%s',
            getattr(request.state, 'request_id', None))
    return rolled_back


def lifecycle_transaction(operation):
    @wraps(operation)
    async def wrapped(db, request, current_user, resource_id, *args):
        user_id = current_user.user_id
        try:
            _require_simulation()
            if request.query_params:
                raise lifecycle_error(422, 'INVALID_INPUT')
            return await operation(db, request, current_user, resource_id, *args)
        except HTTPException as exc:
            rolled_back = await _rollback_lifecycle(db, request)
            if (not rolled_back or exc.status_code >= 500
                    or getattr(exc, 'lifecycle_code', None) == 'STOCK_EVIDENCE_REQUIRED'):
                await _lifecycle_diagnostic(db, request, user_id, getattr(request.state, 'lifecycle_order_id', None))
            if not rolled_back:
                raise lifecycle_error(503, 'AUDIT_UNAVAILABLE') from None
            raise
        except Exception as exc:
            rolled_back = await _rollback_lifecycle(db, request)
            await _lifecycle_diagnostic(db, request, user_id, getattr(request.state, 'lifecycle_order_id', None))
            if isinstance(exc, DBAPIError) and rolled_back and (getattr(exc.orig,'args',()) or (None,))[0] in (1205,1213):
                raise lifecycle_error(503, 'TRANSACTION_RETRY') from None
            raise lifecycle_error(503, 'AUDIT_UNAVAILABLE') from None
    return wrapped


async def _lock_lifecycle(db, request, current_user, order_id, roles):
    actor = await lock_actor(db, request, current_user)
    if actor.role_id not in roles:
        raise lifecycle_error(403, 'ROLE_FORBIDDEN')
    order = (await db.execute(select(Orders).options(lazyload('*')).where(Orders.order_id == order_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if order is None:
        raise lifecycle_error(404, 'RESOURCE_NOT_FOUND')
    request.state.lifecycle_order_id = order.order_id
    return actor, order


def _party(actor, order, items):
    return actor.role_id in (2, 3) and (actor.user_id == order.user_id or
        (actor.role_id == 2 and trusted_single(order, items) and actor.user_id == order.seller_id))


def _unshipped(order, items):
    if order.status not in UNSHIPPED or order.stock_returned_at is not None or any(i.shipped_at for i in items):
        raise lifecycle_error(409, 'ORDER_STATE_CONFLICT')


def _single(order, items):
    if not trusted_single(order, items):
        raise lifecycle_error(409, 'LEGACY_ORDER_RESTRICTED')


async def _audit_order(db, request, actor, order, action, before, after, reason=None):
    await record_required_action(db, request, user_id=actor.user_id, category='ORDER',
        target_type='ORDER', action=action, target_id=order.order_id,
        before_data=before, after_data=after, reason=reason)


async def return_order_stock(db, actor, order, items):
    """Caller holds Order/application/items locks. No commit, no historical inference."""
    _unshipped(order, items)
    if not items or any(not i.product_id or not i.seller_id or not 0 < i.quantity <= 2147483647 for i in items):
        raise lifecycle_error(409, 'STOCK_EVIDENCE_REQUIRED')
    movements = (await db.execute(select(StockMovement).where(StockMovement.order_id == order.order_id)
        .order_by(StockMovement.movement_id).with_for_update()
        .execution_options(populate_existing=True))).scalars().all()
    deducts = {m.order_item_id: m for m in movements if m.kind == 'DEDUCT'}
    if (any(m.kind != 'DEDUCT' for m in movements) or len(deducts) != len(items)
            or len(movements) != len(items) or any(i.order_item_id not in deducts or
                deducts[i.order_item_id].product_id != i.product_id or
                deducts[i.order_item_id].quantity != i.quantity for i in items)):
        raise lifecycle_error(409, 'STOCK_EVIDENCE_REQUIRED')
    legacy = not (trusted_single(order, items) and order.checkout_fingerprint_version and order.buyer_username)
    if legacy and any(not m.evidence_ref or not m.evidence_ref.strip() for m in deducts.values()):
        # Legacy reconciliation is a separately approved process. A ledger row
        # alone must not erase its required approval/evidence trace.
        raise lifecycle_error(409, 'STOCK_EVIDENCE_REQUIRED')
    quantities = {}
    for item in items:
        quantities[item.product_id] = quantities.get(item.product_id, 0) + item.quantity
    products = (await db.execute(select(Products).options(lazyload('*'))
        .where(Products.product_id.in_(quantities)).order_by(Products.product_id)
        .with_for_update().execution_options(populate_existing=True))).scalars().all()
    by_id = {p.product_id: p for p in products}
    if (len(products) != len(quantities) or any(by_id[i.product_id].owner_id != i.seller_id for i in items)
            or any(p.stock < 0 or p.stock + quantities[p.product_id] > 2147483647 for p in products)):
        raise lifecycle_error(409, 'STOCK_EVIDENCE_REQUIRED')
    at = _now()
    for product in products:
        product.stock += quantities[product.product_id]
    for item in items:
        db.add(StockMovement(order_id=order.order_id, order_item_id=item.order_item_id,
            product_id=item.product_id, kind='RETURN', quantity=item.quantity,
            actor_id=actor.user_id, created_at=at,
            evidence_ref=deducts[item.order_item_id].evidence_ref if legacy else None))
    order.status = OrderStatus.CANCELLED.value
    order.stock_returned_at = order.terminal_at = order.status_updated_at = at
    await db.flush()


@lifecycle_transaction
async def request_cancellation(db, request, current_user, order_id, data):
    actor, order = await _lock_lifecycle(db, request, current_user, order_id, (2, 3))
    application = await pending(db, order_id)
    items = await lines(db, order_id)
    if not _party(actor, order, items) and not (
            actor.role_id == 2 and any(i.seller_id == actor.user_id for i in items)):
        raise lifecycle_error(403, 'ROLE_FORBIDDEN')
    _single(order, items)
    _unshipped(order, items)
    if application is not None:
        raise lifecycle_error(409, 'CANCELLATION_PENDING')
    application = OrderCancellation(order_id=order_id, requested_by=actor.user_id,
        reason=data.reason, status='pending', created_at=_now())
    db.add(application)
    await db.flush()
    await _audit_order(db, request, actor, order, 'CANCELLATION_REQUEST',
        {'status': order.status}, {'status': order.status, 'cancellation_id': application.cancellation_id})
    result = CancellationRead.model_validate(application)
    await db.commit()
    return result


async def get_cancellations(db, request, current_user, order_id):
    try:
        actor, order = await _lock_lifecycle(db, request, current_user, order_id, (1, 2, 3))
        applications = (await db.execute(select(OrderCancellation).where(OrderCancellation.order_id == order_id)
            .order_by(OrderCancellation.cancellation_id.desc()).with_for_update()
            .execution_options(populate_existing=True))).scalars().all()
        items = await lines(db, order_id)
        if actor.role_id != 1 and not _party(actor, order, items):
            raise lifecycle_error(403, 'ROLE_FORBIDDEN')
        result = [CancellationRead.model_validate(row) for row in applications]
        if actor.role_id == 1:
            await record_required_action(db, request, user_id=actor.user_id, category='SENSITIVE_READ',
                target_type='ORDER_CANCELLATION', target_id=order_id, action='READ',
                after_data={'result_count': len(result)})
            await db.commit()
        else:
            await db.rollback()
        return result
    except HTTPException:
        if not await _rollback_lifecycle(db, request):
            raise lifecycle_error(503, 'AUDIT_UNAVAILABLE') from None
        raise
    except Exception:
        await _rollback_lifecycle(db, request)
        raise lifecycle_error(503, 'AUDIT_UNAVAILABLE') from None


@lifecycle_transaction
async def review_cancellation(db, request, current_user, cancellation_id, data):
    # Prelookup is only a hint. Current application and ownership are checked under locks.
    order_id = (await db.execute(select(OrderCancellation.order_id).where(
        OrderCancellation.cancellation_id == cancellation_id))).scalar_one_or_none()
    if order_id is None:
        raise lifecycle_error(404, 'RESOURCE_NOT_FOUND')
    actor, order = await _lock_lifecycle(db, request, current_user, order_id, (2, 3))
    application = (await db.execute(select(OrderCancellation).where(
        OrderCancellation.cancellation_id == cancellation_id).with_for_update()
        .execution_options(populate_existing=True))).scalar_one_or_none()
    items = await lines(db, order_id)
    if application is None or application.order_id != order.order_id:
        raise lifecycle_error(409, 'REVIEW_CONFLICT')
    if not _party(actor, order, items):
        raise lifecycle_error(403, 'ROLE_FORBIDDEN')
    if application.requested_by == actor.user_id:
        raise lifecycle_error(403, 'SELF_REVIEW_FORBIDDEN')
    counterpart = order.seller_id if actor.user_id == order.user_id else order.user_id
    if application.requested_by != counterpart:
        raise lifecycle_error(403, 'ROLE_FORBIDDEN')
    _single(order, items)
    if application.status != 'pending':
        if (application.status != data.decision or application.reviewed_by != actor.user_id
                or application.review_note != data.review_note):
            raise lifecycle_error(409, 'REVIEW_CONFLICT')
        result = CancellationRead.model_validate(application)
        await db.rollback()
        return result
    _unshipped(order, items)
    before = {'status': order.status, 'cancellation_status': application.status}
    if data.decision == 'approved':
        await return_order_stock(db, actor, order, items)
    application.status = data.decision
    application.reviewed_by, application.reviewed_at = actor.user_id, _now()
    application.review_note = data.review_note
    await _audit_order(db, request, actor, order, 'CANCELLATION_REVIEW', before,
        {'status': order.status, 'cancellation_id': cancellation_id, 'decision': data.decision,
         'stock_returned': order.stock_returned_at is not None,
         'returned': [{'order_item_id': i.order_item_id, 'product_id': i.product_id, 'quantity': i.quantity}
                      for i in items] if data.decision == 'approved' else []})
    result = CancellationRead.model_validate(application)
    await db.commit()
    return result


@lifecycle_transaction
async def special_cancel(db, request, current_user, order_id, data):
    actor, order = await _lock_lifecycle(db, request, current_user, order_id, (1,))
    application = await pending(db, order_id)
    items = await lines(db, order_id)
    before = {'status': order.status, 'stock_returned': order.stock_returned_at is not None}
    await return_order_stock(db, actor, order, items)
    if application is not None:
        application.status = 'closed_by_admin'
        application.closed_by, application.closed_at = actor.user_id, _now()
        application.closure_reason = data.reason
    await _audit_order(db, request, actor, order, 'SPECIAL_CANCEL', before,
        {'status': order.status, 'stock_returned': True,
         'cancellation_id': application.cancellation_id if application else None,
         'cancellation_status': application.status if application else None,
         'returned': [{'order_item_id': i.order_item_id, 'product_id': i.product_id, 'quantity': i.quantity}
                      for i in items]}, reason=data.reason)
    result = SpecialCancelResult(order=summary(order, items, None, actor),
        cancellation=CancellationRead.model_validate(application) if application else None)
    await db.commit()
    return result


async def update_order_status_service(db, request, background_tasks, current_user, order_id, status_update):
    return await _change_status(db, request, current_user, order_id, status_update)


@lifecycle_transaction
async def _change_status(db, request, current_user, order_id, data):
    actor, order = await _lock_lifecycle(db, request, current_user, order_id, (1, 2))
    application = await pending(db, order_id)
    items = await lines(db, order_id)
    target = data.status.value
    if actor.role_id == 2:
        if target != OrderStatus.SHIPPED.value or not trusted_single(order, items) or order.seller_id != actor.user_id:
            raise lifecycle_error(403, 'ROLE_FORBIDDEN')
        if not order.checkout_fingerprint_version or not order.buyer_username:
            raise lifecycle_error(409, 'ORDER_STATE_CONFLICT')
        if application is not None:
            raise lifecycle_error(409, 'CANCELLATION_PENDING')
        if (order.status != OrderStatus.PENDING_SHIPMENT.value or order.stock_returned_at is not None
                or any(i.shipped_at or i.quantity <= 0 for i in items)):
            raise lifecycle_error(409, 'ORDER_STATE_CONFLICT')
        for item in items:
            item.shipped_at = _now()
    else:
        if target != OrderStatus.COMPLETED.value:
            raise lifecycle_error(403, 'ROLE_FORBIDDEN')
        if order.status != OrderStatus.SHIPPED.value or not items or any(not i.shipped_at for i in items):
            raise lifecycle_error(409, 'ORDER_STATE_CONFLICT')
        order.terminal_at = _now()
    before = order.status
    order.status, order.status_updated_at = target, _now()
    await _audit_order(db, request, actor, order, 'STATUS_CHANGE', {'status': before}, {'status': target})
    result = summary(order, items, application, actor)
    await db.commit()
    return result


async def delete_order_service(db, request, background_tasks, current_user, order_id):
    raise lifecycle_error(409, 'ORDER_STATE_CONFLICT')
