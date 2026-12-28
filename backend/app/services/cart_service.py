"""以買家為範圍處理購物車；購物車數量不會扣減或預留庫存。"""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import lazyload
from app.models.cart_item import CartItem
from app.models.products import Products
from app.models.users import Users
from app.schemas.cart import CartItemRead, CartResponse, ProductSimpleRead


async def _lock_buyer(db, request, user):
    expected_role = user.role_id
    if expected_role not in (2, 3):
        raise HTTPException(status_code=403, detail="Admin 不參與買家流程")
    actor = (await db.execute(select(Users).where(Users.user_id == user.user_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if (not actor or not actor.is_active or actor.role_id != expected_role
            or actor.token_version != request.state.auth_version):
        raise HTTPException(status_code=401, detail="登入狀態已失效，請重新登入")
    from app.core.jwt import verify_session
    await verify_session(db, {"sid": request.state.auth_session_id, "sub": str(actor.user_id)}, for_update=True)
    return actor


async def _product(db, product_id, quantity, actor_id):
    product = (await db.execute(select(Products).options(lazyload(Products.owner))
        .where(Products.product_id == product_id).with_for_update()
        .execution_options(populate_existing=True))).scalar_one_or_none()
    if not product or not product.is_active:
        raise HTTPException(status_code=404, detail="商品已下架或不存在")
    if product.owner_id == actor_id:
        raise HTTPException(status_code=403, detail="不得加入或更新本人商品")
    if quantity > product.stock:
        raise HTTPException(status_code=409, detail="商品庫存不足")
    return product


def _view(item, product, actor_id):
    if product is None:
        # 正常資料會受 FK 保護。若舊資料缺少商品，不自行補造摘要，
        # 也不在 GET 查詢時默默刪除，改由安全錯誤保留異常供追查。
        raise HTTPException(status_code=503, detail="購物車商品資料暫時無法讀取")
    summary = ProductSimpleRead.model_validate(product)
    if not summary.is_active:
        summary.main_image = None
    eligible = (summary.is_active and summary.owner_id != actor_id
                and 0 < item.quantity <= summary.stock and summary.price > 0)
    return CartItemRead(cart_item_id=item.cart_item_id, product_id=item.product_id,
        quantity=item.quantity, product=summary, checkout_eligible=eligible, ineligible_code=None)


async def read_cart(db, request, user):
    try:
        actor = await _lock_buyer(db, request, user)
        # 認證查詢可能已建立 InnoDB 舊快照。等待買家鎖後，必須鎖定讀取最新資料；
        # 只更新 ORM 物件仍可能沿用舊快照，回傳已過時的數量或商品狀態。
        rows = (await db.execute(select(CartItem).options(lazyload(CartItem.product))
            .where(CartItem.user_id == actor.user_id).order_by(CartItem.cart_item_id)
            .with_for_update()
            .execution_options(populate_existing=True))).scalars().all()
        products = {}
        if rows:
            products = {product.product_id: product for product in (await db.execute(
                select(Products).options(lazyload(Products.owner))
                .where(Products.product_id.in_([row.product_id for row in rows]))
                .order_by(Products.product_id).with_for_update()
                .execution_options(populate_existing=True))).scalars().all()}
        result = CartResponse(items=[_view(row, products.get(row.product_id), actor.user_id)
                                     for row in rows], total=len(rows))
        await db.commit()
        return result
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=503, detail="購物車暫時無法讀取，請稍後重試")


async def change_cart(db, request, user, *, data=None, cart_item_id=None, remove=False):
    """以買家鎖依序處理加車、改量與刪除；POST 累加數量，PATCH 設定最終數量。"""
    try:
        actor = await _lock_buyer(db, request, user)
        query = select(CartItem).options(lazyload(CartItem.product)).where(CartItem.user_id == actor.user_id)
        query = query.where(CartItem.cart_item_id == cart_item_id) if cart_item_id is not None else query.where(
            CartItem.product_id == data.product_id)
        item = (await db.execute(query.with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
        if cart_item_id is not None and not item:
            raise HTTPException(status_code=404, detail="購物車項目不存在")
        if remove:
            await db.delete(item)
            response = None
        else:
            quantity = data.quantity + (item.quantity if item and cart_item_id is None else 0)
            if not 1 <= quantity <= 2147483647:
                raise HTTPException(status_code=422, detail="累加數量超過允許範圍")
            product_id = item.product_id if item else data.product_id
            product = await _product(db, product_id, quantity, actor.user_id)
            if item:
                item.quantity = quantity
            else:
                item = CartItem(user_id=actor.user_id, product_id=product_id, quantity=quantity)
                db.add(item)
            await db.flush()
            # 持有買家與商品鎖時先建立 DTO，避免回應混入另一筆異動後的資料。
            response = _view(item, product, actor.user_id)
        await db.commit()
        return response
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=503, detail="購物車操作未能確認成功，請重新查詢後再試")
