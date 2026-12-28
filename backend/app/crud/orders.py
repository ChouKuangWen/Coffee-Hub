# app/crud/orders.py
from enum import Enum
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import delete
from sqlalchemy.orm import selectinload
from app.models.orders import Orders
from app.models.order_items import OrderItems
from app.models.products import Products
from app.schemas.orders import OrderCreate, OrderUpdateStatus
from datetime import datetime

# 建立訂單
async def create_order(db: AsyncSession, order: OrderCreate):
    new_order = Orders(**order.model_dump(mode="json"))
    db.add(new_order)
    await db.flush()
    return new_order

# 查詢單筆訂單
async def get_order(db: AsyncSession, order_id: int):
    result = await db.execute(
        select(Orders).where(Orders.order_id == order_id)
    )
    return result.scalars().first()

# 一併載入訂單明細，供 Service 驗證權限及組合詳細回應。
async def get_order_with_items(db: AsyncSession, order_id: int):
    """
    載入訂單、明細及其商品關聯，供呼叫端後續處理。
    此函式不驗證角色權限，對外回應仍須由 Service 授權並組合 DTO。
    """
    result = await db.execute(
        select(Orders)
        .options(
            selectinload(Orders.order_items)      # 載入訂單明細
            .selectinload(OrderItems.product) # 嵌套載入產品資訊 (內含 owner_id)
        )
        .where(Orders.order_id == order_id)
    )
    return result.scalars().first()

# 依買家查詢訂單
async def get_orders_by_user(db: AsyncSession, user_id: int):
    result = await db.execute(
        select(Orders)
        .options(selectinload(Orders.order_items)) # 預先載入明細，避免取用時才觸發非預期的延遲查詢。
        .where(Orders.user_id == user_id)
    )
    return result.scalars().all()

# 依 Seller 查詢訂單
async def get_orders_by_seller(db: AsyncSession, seller_id: int):
    stmt = (
        select(Orders)
        .join(OrderItems, Orders.order_id == OrderItems.order_id)
        .join(Products, OrderItems.product_id == Products.product_id)
        .where(Products.owner_id == seller_id)
        .options(selectinload(Orders.order_items)) # 預加載明細
        .distinct()
    )
    result = await db.execute(stmt)
    return result.scalars().all()

# Admin 查詢全部訂單
async def get_all_orders(db: AsyncSession):
    result = await db.execute(select(Orders).options(selectinload(Orders.order_items)))
    return result.scalars().all()

# 更新訂單狀態
async def update_order_status(db: AsyncSession, order, new_status: str):
    order.status = new_status
    if hasattr(order, "status_updated_at"):
        order.status_updated_at = datetime.now()

    await db.flush()
    return order

# 刪除訂單
async def delete_order(db: AsyncSession, order: Orders):
    await db.execute(
        delete(OrderItems).where(OrderItems.order_id == order.order_id)
    )
    await db.delete(order)
    await db.flush()
    return order
