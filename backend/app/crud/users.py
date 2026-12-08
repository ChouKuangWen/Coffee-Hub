from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy import func
from typing import List, Optional
from app.models.users import Users
from app.schemas.users import UserCreate, UserUpdate

# 非同步取得單一使用者資料
async def get_user_by_id(db: AsyncSession, user_id: int, *, for_update=False) -> Optional[Users]:
    # 用 select 查詢符合 user_id 的使用者
    query = select(Users).where(Users.user_id == user_id)
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(query)
    # scalars() 把結果轉成 ORM 物件列表，再用 first() 取得第一筆或 None
    return result.scalars().first()

# 非同步取得所有使用者
async def get_all_users(db: AsyncSession, *, page: int, limit: int):
    # 直接投影摘要欄位，不從資料庫載入整批會員個資或 ORM 關聯。
    total = (await db.execute(select(func.count()).select_from(Users))).scalar_one()
    rows = await db.execute(select(
        Users.user_id, Users.username, Users.role_id, Users.is_active, Users.created_at,
    ).order_by(Users.user_id).offset((page - 1) * limit).limit(limit))
    return rows.mappings().all(), total

# 非同步新增使用者（密碼已 hash 過）
async def create_user_db(db: AsyncSession, user: UserCreate) -> Users:
    # 建立 ORM 物件，注意密碼為已 hash 版本
    new_user = Users(
        username=user.username,
        email=user.email,
        phone=user.phone,
        address=user.address,
        role_id=3,
        password_hash=user.password
    )
    db.add(new_user)          # 加入當前交易 Session
    await db.flush()       # 提交資料庫變更
    return new_user           # 回傳 ORM 物件

# 非同步更新使用者，只更新有提供的欄位
async def update_user_crud(db: AsyncSession, user_id: int, user_update: UserUpdate, *, db_user=None) -> Optional[Users]:
    if db_user is None:
        db_user = await get_user_by_id(db, user_id)
    if not db_user:
        return None          # 找不到使用者則回傳 None
    update_data = user_update.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        if key in {"username", "email", "phone", "address"}:
            setattr(db_user, key, value)

    await db.flush()    # 提交資料庫變更
    return db_user

# 非同步刪除使用者
async def delete_user_crud(db: AsyncSession, user_id: int) -> Optional[Users]:
    db_user = await get_user_by_id(db, user_id)
    if not db_user:
        return None         # 找不到使用者回傳 None
    await db.delete(db_user)  # 刪除 ORM 物件
    await db.flush()        # 提交變更
    return db_user             # 刪除成功回傳
