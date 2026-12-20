from pydantic import BaseModel, Field, field_validator, field_serializer, ConfigDict
from typing import Optional, List
from decimal import Decimal
from enum import Enum

# 定義類別列舉 (確保 API 傳入的值合法)
class ProductCategory(str, Enum):
    green_bean = "green_bean"
    roasted_bean = "roasted_bean"


# 共用欄位（給 Create、Read、Update 繼承）
class ProductBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="商品名稱")
    # 圖片相關 (使用 str 或 HttpUrl)
    main_image: Optional[str] = Field(None, max_length=512, description="主圖 URL")
    sub_images: Optional[List[str]] = Field(default_factory=list, description="副圖 URL 清單 (最多三張)")
    
    price: Decimal = Field(..., gt=0, max_digits=10, decimal_places=2, description="價格")
    stock: int = Field(default=0, ge=0, le=2147483647, strict=True, description="庫存數量")
    product_category: ProductCategory = Field(default=ProductCategory.roasted_bean)
    
    # 產地與專業規格
    continent: Optional[str] = Field(None, max_length=20)
    country: Optional[str] = Field(None, max_length=100)
    region: Optional[str] = Field(None, max_length=100)
    process_method: Optional[str] = Field(None, max_length=50)
    roast_level: Optional[str] = Field(None, max_length=50)
    variety: Optional[str] = Field(None, max_length=100)
    grade_size: Optional[str] = Field(None, max_length=50)
    harvest_year: Optional[str] = Field(None, max_length=20)
    altitude: Optional[str] = Field(None, max_length=50)
    
    # 物理指標與描述
    moisture_content: Optional[Decimal] = Field(None, max_digits=4, decimal_places=2)
    density: Optional[int] = Field(None, ge=-2147483648, le=2147483647, strict=True)
    flavor_tags: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None            #描述
    is_active: bool = Field(True, strict=True)

    @field_serializer('price', when_used='json')
    def money(self, value):
        return format(value, '.2f')

    @field_validator('name')
    @classmethod
    def nonblank_name(cls, value):
        if not value.strip():
            raise ValueError('商品名稱不可為空白')
        return value

    # 核心邏輯：限制副圖數量最多 3 張
    @field_validator('sub_images')
    @classmethod
    def limit_sub_images_count(cls, v):
        if v is not None and len(v) > 3:
            raise ValueError('副圖數量最多只能上傳 3 張')
        return v

# 建立商品時使用的 schema（要送到後端）
class ProductCreate(ProductBase):
    model_config = ConfigDict(extra='forbid')

# 回傳商品資料用（包含 ID）
class PublicProduct(ProductBase):
    product_id: int
    owner_id: int

    @field_validator('sub_images', mode='before')
    @classmethod
    def image_list(cls, value):
        return value or []

    model_config = ConfigDict(from_attributes=True)


# 相同欄位形狀，管理 DTO 可包含下架商品，但不增加會員欄位。
class ProductRead(PublicProduct):
    pass

# 商品更新時使用（允許部分欄位）
class ProductUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    price: Optional[Decimal] = Field(None, gt=0, max_digits=10, decimal_places=2)
    main_image: Optional[str] = Field(None, max_length=512)
    sub_images: Optional[List[str]] = None
    stock: Optional[int] = Field(None, ge=0, le=2147483647, strict=True)
    product_category: Optional[ProductCategory] = None
    continent: Optional[str] = Field(None, max_length=20)
    country: Optional[str] = Field(None, max_length=100)
    region: Optional[str] = Field(None, max_length=100)
    process_method: Optional[str] = Field(None, max_length=50)
    roast_level: Optional[str] = Field(None, max_length=50)
    variety: Optional[str] = Field(None, max_length=100)
    grade_size: Optional[str] = Field(None, max_length=50)
    harvest_year: Optional[str] = Field(None, max_length=20)
    altitude: Optional[str] = Field(None, max_length=50)
    moisture_content: Optional[Decimal] = Field(None, max_digits=4, decimal_places=2)
    density: Optional[int] = Field(None, ge=-2147483648, le=2147483647, strict=True)
    flavor_tags: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    is_active: Optional[bool] = Field(None, strict=True)

    @field_validator('name')
    @classmethod
    def nonblank_name(cls, value):
        if value is not None and not value.strip():
            raise ValueError('商品名稱不可為空白')
        return value

    @field_validator('name', 'price', 'stock', 'product_category', 'is_active')
    @classmethod
    def required_when_present(cls, value):
        if value is None:
            raise ValueError('此欄位不可為 null')
        return value

    @field_validator('sub_images')
    @classmethod
    def limit_sub_images_count(cls, v):
        if v is not None and len(v) > 3:
            raise ValueError('副圖數量最多只能上傳 3 張')
        return v

    model_config = ConfigDict(from_attributes=True, extra='forbid')

# 前台公開列表 (含完整分頁資訊)
class ProductPublicResponse(BaseModel):
    items: List[PublicProduct]
    total: int
    page: int
    limit: int
    model_config = ConfigDict(from_attributes=True)

# 後台 Dashboard 列表 (結構較簡單)
class ProductDashboardResponse(BaseModel):
    items: List[ProductRead]
    total: int
    page: int
    limit: int
    model_config = ConfigDict(from_attributes=True)


class ProductPageQuery(BaseModel):
    page: int = Field(1, ge=1)
    limit: int = Field(25, ge=1, le=100)
    model_config = ConfigDict(extra='forbid')


class ProductPublicQuery(ProductPageQuery):
    category: Optional[str] = None
    country: Optional[str] = Field(None, max_length=100)
    roast_level: Optional[str] = Field(None, max_length=50)
    sort_by_sales: bool = False

    @field_validator('category', 'country', 'roast_level', mode='before')
    @classmethod
    def empty_filter(cls, value):
        return value.strip() or None if isinstance(value, str) else value

    @field_validator('category')
    @classmethod
    def category_filter(cls, value):
        if value is not None:
            return ProductCategory(value).value
        return value
