from pydantic import BaseModel, EmailStr, ConfigDict, Field, field_validator
from typing import Optional, Literal
from datetime import datetime             # 匯入 datetime，用於建立時間欄位

# 共用欄位基礎模型：用於其他 schema 繼承（避免重複）
class UserBase(BaseModel):
    username: str
    email: EmailStr
    phone: str
    address: str
    role_id: int

# 建立新使用者時使用的 Schema，包含 password 欄位
class UserCreate(UserBase):
    # 一般建立帳號一律是 Customer；升 Seller 必須走核准流程。
    role_id: Literal[3] = 3
    password: str           # 密碼（明文傳入後端，後端雜湊儲存）
    model_config = ConfigDict(extra="forbid")

# 從資料庫讀取並回傳使用者資料時使用的 Schema
class UserRead(UserBase):
    is_active: bool = True
    user_id: int            # 使用者編號（資料庫主鍵）
    created_at: datetime    # 使用者註冊時間（自動生成）
    model_config = ConfigDict(from_attributes=True)


class AdminUserSummary(BaseModel):
    user_id: int
    username: str
    role_id: int
    is_active: bool
    created_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


class AdminUserPage(BaseModel):
    items: list[AdminUserSummary]
    total: int
    page: int
    limit: int


class AdminUserQuery(BaseModel):
    page: int = Field(1, ge=1)
    limit: int = Field(25, ge=1, le=100)
    model_config = ConfigDict(extra="forbid")


class AdminMemberDetail(UserRead):
    """與本人資料形狀相同，但只用於可靠審計後的 Admin 單筆查閱。"""


# 使用者登入時傳入帳號與密碼的 Schema
class UserLogin(BaseModel):
    username: str      # 使用者帳號
    password: str      # 使用者密碼

# 更新使用者資料時使用的 Schema（允許部分欄位為空）
class UserUpdate(BaseModel):
    username: Optional[str] = Field(None, min_length=1, max_length=50)
    email: Optional[EmailStr] = Field(None, max_length=100)
    phone: Optional[str] = Field(None, max_length=20)
    address: Optional[str] = Field(None, max_length=255)
    # 明確拒絕 role_id／password_hash 等非個資欄位，而不是靜默忽略。
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    @field_validator("username", "email", "phone", "address")
    @classmethod
    def reject_explicit_null(cls, value):
        if value is None:
            raise ValueError("會員欄位不可為 null；不修改時請省略欄位")
        return value

    @field_validator("username")
    @classmethod
    def reject_blank_name(cls, value):
        if not value.strip():
            raise ValueError("帳號名稱不可為空白")
        return value

# 用來取代原本的 dict 回傳，讓 Swagger 顯示明確訊息
class MessageResponse(BaseModel):
    message: str


class UserActivationUpdate(BaseModel):
    is_active: bool
    model_config = ConfigDict(extra="forbid", strict=True)


class SellerApplicationReview(BaseModel):
    decision: Literal["approved", "rejected"]
    model_config = ConfigDict(extra="forbid")


class SellerApplicationRead(BaseModel):
    application_id: int
    user_id: int
    status: Literal["pending", "approved", "rejected"]
    created_at: datetime
    reviewed_by: Optional[int] = None
    reviewed_at: Optional[datetime] = None
    model_config = ConfigDict(from_attributes=True)


class SellerApplicationList(BaseModel):
    items: list[SellerApplicationRead]

# 使用者登入或刷新 token 時，後端回傳給前端的資料格式
class TokenResponse(BaseModel):
    access_token: Optional[str] = None
    refresh_token: Optional[str] = None
    token_type: str = "bearer"
    role: str          # 角色
    role_id: int       # 角色 ID
    user_id: int       # 使用者 ID
    jti: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)



class LoginResult(BaseModel):
    user_id: int
    role_id: int
    role: str
    redirect_to: str
