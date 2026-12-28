# backend/app/services/user_service.py
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import IntegrityError
from fastapi import Request, BackgroundTasks, HTTPException
from app.crud.users import (
    get_all_users, get_user_by_id,
    create_user_db, update_user_crud
)
from app.schemas.users import UserCreate, UserUpdate, UserRead, AdminMemberDetail, AdminUserPage
from app.core.security import hash_password
from app.services.audit_log_service import log_action, record_sensitive_read, lock_admin
from app.core.sanitizer import sanitize_user_input
from app.models.users import Users
from pydantic import ValidationError

# 取得所有使用者
async def service_get_all_users(db: AsyncSession, request: Request, current_user: Users, *, page=1, limit=25):
    if current_user.role_id != 1:
        raise HTTPException(status_code=403, detail="只有 Admin 可以查看所有使用者")
    try:
        await lock_admin(db, request, current_user)
        users, total = await get_all_users(db, page=page, limit=limit)
        result = AdminUserPage(items=users, total=total, page=page, limit=limit)
        # 摘要不屬完整敏感查閱；結束唯讀 Transaction 並釋放授權檢查的行鎖。
        await db.commit()
        return result
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="無法讀取會員列表，請稍後重試")

# 取得單一使用者
async def service_get_user(db: AsyncSession, request: Request, current_user: Users, user_id: int):
    if current_user.role_id != 1 and current_user.user_id != user_id:
        # 不以回應差異揭露他人帳號是否存在。
        raise HTTPException(status_code=404, detail="資料不存在或無法存取")
    user = await get_user_by_id(db, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="資料不存在或無法存取")
    if current_user.role_id == 1 and current_user.user_id != user_id:
        result = AdminMemberDetail.model_validate(user)
        await record_sensitive_read(db, request, current_user, "USER", user_id)
        return result
    return UserRead.model_validate(user)

# 建立使用者
async def service_create_user(
    db: AsyncSession, request: Request, background_tasks: BackgroundTasks,
    current_user: Users, user: UserCreate
):
    if current_user.role_id != 1:
        raise HTTPException(status_code=403, detail="只有 Admin 可以建立使用者")
    if user.role_id != 3:
        raise HTTPException(status_code=403, detail="一般新增僅能建立 Customer；Seller 須經核准流程")
    # [安全] 在 Service 層做淨化與密碼雜湊
    user.username = sanitize_user_input(user.username)
    user.address = sanitize_user_input(user.address)
    user.password = hash_password(user.password)

    # 呼叫 CRUD 建立使用者
    # [交易控制] 主交易 commit
    try:
        new_user = await create_user_db(db, user)
        await log_action(
            db=db, background_tasks=background_tasks, request=request,
            user_id=current_user.user_id, category="USER", action="CREATE",
            target_id=str(new_user.user_id),
            after_data={"role_id": 3},
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Email 或帳號名稱已被使用")
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="建立使用者失敗")


    return await get_user_by_id(db, new_user.user_id)

# 更新使用者
async def service_update_user(
    db: AsyncSession, request: Request, background_tasks: BackgroundTasks,
    current_user: Users, user_id: int, user_update: UserUpdate
):
    # REV-04／API-10 限定本人更新個資；Admin 身分也不能取得代改他人的例外。
    if current_user.user_id != user_id:
        raise HTTPException(status_code=403, detail="無權限修改此使用者")
    expected_role = current_user.role_id

    changed_fields = set(user_update.model_fields_set)
    if not changed_fields <= {"username", "email", "phone", "address"}:
        raise HTTPException(status_code=403, detail="角色及帳號狀態不可透過個資更新變更")

    # [安全] 在 Service 層做淨化
    if "username" in changed_fields:
        user_update.username = sanitize_user_input(user_update.username)
        if not user_update.username.strip():
            raise HTTPException(status_code=422, detail="帳號名稱不可為空白")
    if "address" in changed_fields:
        user_update.address = sanitize_user_input(user_update.address)

    try:
        # 淨化可能增加文字長度，寫入前再次套用相同 Schema。
        user_update = UserUpdate.model_validate(user_update.model_dump(exclude_unset=True))
        locked = await get_user_by_id(db, user_id, for_update=True)
        if not locked:
            raise HTTPException(status_code=404, detail="資料不存在或無法存取")
        if (not locked.is_active or locked.role_id != expected_role or locked.role_id not in (1, 2, 3)
                or locked.token_version != request.state.auth_version):
            raise HTTPException(status_code=401, detail="登入狀態已失效，請重新登入")
        from app.core.jwt import verify_session
        await verify_session(db, {"sid": request.state.auth_session_id, "sub": str(user_id)}, for_update=True)
        updated_user = await update_user_crud(db, user_id, user_update, db_user=locked)
        result = UserRead.model_validate(updated_user)
        await log_action(
            db=db, background_tasks=background_tasks, request=request,
            user_id=current_user.user_id, category="ACCOUNT" if current_user.role_id == 1 else "USER", action="UPDATE",
            target_id=str(user_id),
            after_data={"changed_fields": sorted(changed_fields)},
        )
        await db.commit()
    except ValidationError:
        await db.rollback()
        raise HTTPException(status_code=422, detail="個資欄位的格式或長度不符合要求")
    except HTTPException:
        await db.rollback()
        raise
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Email 或帳號名稱已被使用")
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="更新使用者失敗")


    return result

# 舊 DELETE 入口保留相容性，但業務效果為停用，絕不硬刪。
async def service_delete_user(db: AsyncSession, request: Request, background_tasks: BackgroundTasks,
                              current_user: Users, user_id: int):
    from app.services.account_service import set_user_activation
    return await set_user_activation(db, request, current_user, user_id, False)
