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


async def _lock_lifecycle(db, request, current_user, order_id, roles):
    # 與前三批一致：先鎖操作者，再鎖訂單；商品依 ID 固定順序鎖定。
    actor = (await db.execute(select(Users).where(Users.user_id == current_user.user_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if (not actor or not actor.is_active or actor.role_id not in roles
            or actor.token_version != request.state.auth_version):
        raise HTTPException(status_code=403, detail="目前帳號無權執行此操作")
    order = (await db.execute(select(Orders).where(Orders.order_id == order_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="訂單不存在")
    return actor, order


async def _lock_order_items(db, order_id):
    return (await db.execute(select(OrderItems).options(lazyload("*"))
        .where(OrderItems.order_id == order_id).order_by(OrderItems.order_item_id)
        .with_for_update().execution_options(populate_existing=True))).scalars().all()


async def _audit_order(db, request, actor, order, action, before, after):
    await record_required_action(db, request, user_id=actor.user_id, category="ORDER",
        target_type="ORDER", action=action, target_id=order.order_id,
        before_data=before, after_data=after)


async def request_cancellation(db, request, current_user, order_id, data):
    _require_simulation()
    try:
        actor, order = await _lock_lifecycle(db, request, current_user, order_id, (2, 3))
        if order.user_id != actor.user_id:
            raise HTTPException(status_code=403, detail="只能申請取消本人訂單")
        if order.status not in ("待付款", "已付款", "待出貨"):
            raise HTTPException(status_code=409, detail="目前狀態不允許一般取消申請")
        items = await _lock_order_items(db, order_id)
        if any(item.shipped_at is not None for item in items):
            raise HTTPException(status_code=409, detail="已有品項出貨，不允許一般整單取消")
        pending = (await db.execute(select(OrderCancellation).where(
            OrderCancellation.order_id == order_id, OrderCancellation.status == "pending")
            .with_for_update())).scalar_one_or_none()
        if pending:
            if pending.reason != data.reason:
                raise HTTPException(status_code=409, detail="已有待審取消申請")
            result = CancellationRead.model_validate(pending)
            await db.commit()
            return result
        cancellation = OrderCancellation(order_id=order_id, requested_by=actor.user_id, reason=data.reason)
        db.add(cancellation)
        await db.flush()
        await _audit_order(db, request, actor, order, "CANCELLATION_REQUEST",
            {"status": order.status}, {"status": order.status, "cancellation_id": cancellation.cancellation_id})
        await db.refresh(cancellation)
        result = CancellationRead.model_validate(cancellation)
        await db.commit()
        return result
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="取消申請或必要審計失敗，未完成操作")


async def get_cancellations(db, current_user, order_id):
    order = (await db.execute(select(Orders).where(Orders.order_id == order_id))).scalar_one_or_none()
    if not order:
        raise HTTPException(status_code=404, detail="訂單不存在")
    if current_user.role_id != 1 and order.user_id != current_user.user_id:
        raise HTTPException(status_code=403, detail="無權查看取消申請")
    return (await db.execute(select(OrderCancellation).where(OrderCancellation.order_id == order_id)
        .order_by(OrderCancellation.cancellation_id.desc()))).scalars().all()


async def review_cancellation(db, request, current_user, cancellation_id, data):
    _require_simulation()
    if current_user.role_id != 1:
        raise HTTPException(status_code=403, detail="僅 Admin 可以審核取消申請")
    try:
        order_id = (await db.execute(select(OrderCancellation.order_id).where(
            OrderCancellation.cancellation_id == cancellation_id))).scalar_one_or_none()
        if order_id is None:
            raise HTTPException(status_code=404, detail="取消申請不存在")
        actor, order = await _lock_lifecycle(db, request, current_user, order_id, (1,))
        cancellation = (await db.execute(select(OrderCancellation).where(
            OrderCancellation.cancellation_id == cancellation_id).with_for_update()
            .execution_options(populate_existing=True))).scalar_one()
        if cancellation.status != "pending":
            if cancellation.status != data.decision or cancellation.review_note != data.review_note:
                raise HTTPException(status_code=409, detail="已完成審核，不可變更決定")
            result = CancellationRead.model_validate(cancellation)
            await db.commit()
            return result
        before = {"status": order.status, "stock_returned": order.stock_returned_at is not None,
                  "cancellation_status": cancellation.status}
        returned = []
        if data.decision == "approved":
            if order.status not in ("待付款", "已付款", "待出貨"):
                raise HTTPException(status_code=409, detail="已出貨或目前狀態不允許取消")
            if not order.stock_deducted or order.stock_returned_at is not None:
                raise HTTPException(status_code=409, detail="缺少可信扣庫存證據，或已退還庫存")
            items = await _lock_order_items(db, order_id)
            if any(item.shipped_at is not None for item in items):
                raise HTTPException(status_code=409, detail="已有品項出貨，不允許核准整單取消")
            if not items or any(item.product_id is None or item.quantity <= 0 for item in items):
                raise HTTPException(status_code=409, detail="歷史商品資料不足，無法安全退庫存")
            quantities = {}
            for item in items:
                quantities[item.product_id] = quantities.get(item.product_id, 0) + item.quantity
            products = (await db.execute(select(Products).options(lazyload(Products.owner))
                .where(Products.product_id.in_(quantities)).order_by(Products.product_id)
                .with_for_update().execution_options(populate_existing=True))).scalars().all()
            if len(products) != len(quantities) or any(
                    p.stock < 0 or p.stock + quantities[p.product_id] > 2147483647 for p in products):
                raise HTTPException(status_code=409, detail="商品不存在或退庫存超出可儲存範圍")
            for product in products:
                product.stock += quantities[product.product_id]
                returned.append({"product_id": product.product_id, "quantity": quantities[product.product_id]})
            order.status = "已取消"
            order.status_updated_at = _now()
            order.stock_returned_at = _now()
        cancellation.status = data.decision
        cancellation.reviewed_by = actor.user_id
        cancellation.reviewed_at = _now()
        cancellation.review_note = data.review_note
        await _audit_order(db, request, actor, order, "CANCELLATION_REVIEW", before,
            {"status": order.status, "cancellation_id": cancellation_id,
             "decision": data.decision, "returned": returned})
        result = CancellationRead.model_validate(cancellation)
        await db.commit()
        return result
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="取消審核、退庫存或必要審計失敗，所有異動已回滾")


async def update_order_status_service(db, request, background_tasks, current_user, order_id, status_update):
    _require_simulation()
    try:
        actor, order = await _lock_lifecycle(db, request, current_user, order_id, (1, 2))
        target = status_update.status.value
        items = await _lock_order_items(db, order_id)
        if not order.stock_deducted or order.stock_returned_at is not None:
            raise HTTPException(status_code=409, detail="非可驗證的有效模擬訂單")
        if actor.role_id == 2:
            owned = [item for item in items if item.seller_id == actor.user_id]
            if not owned:
                raise HTTPException(status_code=403, detail="不能操作其他 Seller 的出貨品項")
            if target != "已出貨":
                raise HTTPException(status_code=403, detail="Seller 僅可標記本人品項已出貨")
            if order.status not in ("待出貨", "已出貨") or any(item.seller_id is None for item in items):
                raise HTTPException(status_code=409, detail="目前狀態或歷史快照不允許出貨")
            changed = [item for item in owned if item.shipped_at is None]
            if changed:
                if order.status != "待出貨":
                    raise HTTPException(status_code=409, detail="訂單與品項出貨狀態不一致")
                before = order.status
                for item in changed:
                    item.shipped_at = _now()
                if all(item.shipped_at is not None for item in items):
                    order.status = "已出貨"
                    order.status_updated_at = _now()
                await _audit_order(db, request, actor, order, "SHIP_ITEMS",
                    {"status": before, "items": [{"order_item_id": item.order_item_id, "shipped_at": None} for item in changed]},
                    {"status": order.status, "items": [{"order_item_id": item.order_item_id, "shipped_at": item.shipped_at.isoformat()} for item in changed]})
        else:
            if target != "已完成":
                raise HTTPException(status_code=409, detail="Admin 僅可將已出貨改為已完成；取消請走審核")
            if order.status != "已完成":
                if order.status != "已出貨" or not items or any(item.shipped_at is None for item in items):
                    raise HTTPException(status_code=409, detail="全部品項已出貨後才能完成")
                before = order.status
                order.status = target
                order.status_updated_at = _now()
                await _audit_order(db, request, actor, order, "STATUS_CHANGE", {"status": before}, {"status": target})
        result = (OrderRead.model_validate(order) if actor.role_id == 1
                  else seller_order_view(order, actor.user_id, items))
        await db.commit()
        return result
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="訂單狀態或必要審計失敗，未完成操作")


async def delete_order_service(db, request, background_tasks, current_user, order_id):
    raise HTTPException(status_code=409, detail="訂單歷史不可刪除")
