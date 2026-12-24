# backend/app/main.py
from fastapi import FastAPI, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from app.api import auth, users, products, orders, order_items, upload, cart, audit_logs  # 載入 auth API 路由模組
from app.core.csp_middleware import CSPMiddleware
from app.core.rate_limit import limiter
import os
import re
from app.core.browser_security import browser_security, allowed_origins, cookie_options
from app.core.request_id_middleware import request_id_middleware
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.exception_handlers import http_exception_handler

"""應用程式實例"""
app = FastAPI(
    title="JWT Auth API",
    description="簡易 JWT 驗證系統",
    version="1.0.0"
)


def member_read_request(request):
    path = request.url.path
    return request.method == "GET" and (
        path in {"/users", "/users/"} or
        (re.fullmatch(r"/users/[^/]+", path) and path != "/users/seller-applications")
    )


def profile_update_request(request):
    return (request.method == "PUT" and bool(re.fullmatch(r"/users/[^/]+", request.url.path))
            and request.url.path != "/users/seller-applications")


def account_lifecycle_request(request):
    path = request.url.path
    return (path == "/users/seller-applications" and request.method in {"GET", "POST"}) or (
        request.method == "PATCH" and bool(re.fullmatch(
            r"/users/(?:seller-applications/[^/]+|[^/]+/activation)", path)))


def order_read_request(request):
    return request.method == 'GET' and (
        bool(re.fullmatch(r'/orders/(?:user/[^/]+|seller|all|[^/]+)', request.url.path))
        or request.url.path.startswith('/order_items/'))


def order_lifecycle_request(request):
    return bool(re.fullmatch(r'/orders/(?:[^/]+/(?:cancellation-requests|special-cancel|status)|cancellation-requests/[^/]+)', request.url.path))


# 已整合的認證與會員查詢 API 使用安全錯誤格式，其餘保留既有契約。
@app.exception_handler(StarletteHTTPException)
async def auth_http_error(request, exc):
    product_request = request.url.path == '/products' or request.url.path.startswith('/products/')
    image_request = request.url.path.startswith('/upload/')
    cart_request = request.url.path == '/cart' or request.url.path.startswith('/cart/')
    checkout_request = (request.method == 'POST' and request.url.path == '/orders/') or request.url.path.startswith('/orders/checkout-result/')
    order_read = order_read_request(request)
    order_lifecycle = order_lifecycle_request(request)
    member_read = member_read_request(request)
    profile_update = profile_update_request(request)
    account_lifecycle = account_lifecycle_request(request)
    audit_request = request.url.path in ('/audit-logs', '/audit-logs/cleanup')
    if not request.url.path.startswith("/auth/") and not member_read and not profile_update and not account_lifecycle and not product_request and not image_request and not cart_request and not checkout_request and not order_read and not order_lifecycle and not audit_request:
        return await http_exception_handler(request, exc)
    login_entry = request.url.path in ("/auth/login", "/auth/admin/login")
    code = {
        401: "LOGIN_FAILED" if login_entry else "AUTH_INVALID",
        403: "MEMBER_UPDATE_FORBIDDEN" if profile_update else (
            "ROLE_FORBIDDEN" if member_read or account_lifecycle else ("LOGIN_ENTRY_FORBIDDEN" if login_entry else "FORBIDDEN")),
        404: "RESOURCE_NOT_FOUND",
        409: ("APPLICATION_PENDING" if request.method == "POST" else "APPLICATION_DECIDED")
             if account_lifecycle else "ACCOUNT_CONFLICT",
        422: "INVALID_INPUT",
        503: "AUDIT_UNAVAILABLE",
    }.get(exc.status_code)
    if product_request:
        code = {401: 'AUTH_INVALID', 403: 'ROLE_FORBIDDEN', 404: 'RESOURCE_NOT_FOUND',
                422: 'INVALID_INPUT', 503: 'AUDIT_UNAVAILABLE'}.get(exc.status_code)
        if exc.status_code == 403 and exc.detail == '目前身分不能修改這些商品欄位':
            code = 'PRODUCT_FIELD_FORBIDDEN'
        if exc.status_code == 409 and '圖片' in str(exc.detail):
            code = 'IMAGE_REFERENCE_INVALID'
    if image_request:
        code = {401: 'AUTH_INVALID', 403: 'ROLE_FORBIDDEN', 404: 'RESOURCE_NOT_FOUND',
                409: 'IMAGE_REFERENCE_INVALID', 413: 'IMAGE_TOO_LARGE', 415: 'IMAGE_FORMAT_INVALID',
                422: 'INVALID_INPUT', 503: 'STORAGE_UNAVAILABLE'}.get(exc.status_code)
        if exc.status_code == 403 and exc.detail == '實際圖片刪除預設關閉':
            code = 'CLEANUP_NOT_ENABLED'
    if cart_request:
        code = {401: 'AUTH_INVALID', 403: 'ROLE_FORBIDDEN', 404: 'RESOURCE_NOT_FOUND',
                409: 'INSUFFICIENT_STOCK', 422: 'INVALID_INPUT', 503: 'SERVICE_UNAVAILABLE'}.get(exc.status_code)
        if exc.status_code == 403 and exc.detail == '不得加入或更新本人商品':
            code = 'SELF_PURCHASE_FORBIDDEN'
    if order_read and not checkout_request:
        code = {401: 'AUTH_INVALID', 403: 'ROLE_FORBIDDEN', 404: 'RESOURCE_NOT_FOUND',
                422: 'INVALID_INPUT', 503: 'AUDIT_UNAVAILABLE'}.get(exc.status_code)
    if checkout_request:
        code = getattr(exc, 'checkout_code', None) or {
            401:'AUTH_INVALID', 403:'ROLE_FORBIDDEN', 422:'INVALID_INPUT',
            503:'CHECKOUT_RESULT_UNKNOWN', 500:'CHECKOUT_FAILED'}.get(exc.status_code)
    if order_lifecycle:
        code = getattr(exc, 'lifecycle_code', None) or {
            401: 'AUTH_INVALID', 403: 'ROLE_FORBIDDEN', 404: 'RESOURCE_NOT_FOUND',
            409: 'ORDER_STATE_CONFLICT', 422: 'INVALID_INPUT', 503: 'AUDIT_UNAVAILABLE'}.get(exc.status_code)
    if audit_request:
        code = getattr(exc, 'audit_code', None) or {
            401: 'AUTH_INVALID', 403: 'ROLE_FORBIDDEN', 422: 'INVALID_INPUT',
            503: 'AUDIT_UNAVAILABLE'}.get(exc.status_code)
    if code is None:
        return await http_exception_handler(request, exc)
    return JSONResponse(status_code=exc.status_code, content={
        "detail": exc.detail, "code": code,
        "request_id": getattr(request.state, "request_id", None),
    }, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request, exc):
    # FastAPI 預設 input 可能含密碼或完整 payload；僅回傳修正輸入所需資訊。
    content = {"detail": [
        {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]}
    if (request.url.path.startswith("/auth/") or member_read_request(request)
            or profile_update_request(request) or account_lifecycle_request(request)
            or request.url.path == '/products' or request.url.path.startswith('/products/')
            or request.url.path.startswith('/upload/')
            or request.url.path == '/cart' or request.url.path.startswith('/cart/')
            or request.url.path == '/orders/' or request.url.path.startswith('/orders/checkout-result/')
            or order_read_request(request) or order_lifecycle_request(request)
            or request.url.path in ('/audit-logs', '/audit-logs/cleanup')):
        forbidden = profile_update_request(request) and any(error['type'] == 'extra_forbidden' for error in exc.errors())
        content.update(code="FIELD_FORBIDDEN" if forbidden else "INVALID_INPUT",
                       request_id=getattr(request.state, "request_id", None))
    return JSONResponse(status_code=422, content=content)

""" 限流器配置 """
# 將 limiter 掛載到 app 狀態中，讓全域都能存取
app.state.limiter = limiter
# 註冊錯誤處理：當使用者請求太快時，回傳 429 Too Many Requests
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

""" Swagger檢查路徑 """
# 1. 服務根路徑 (Root Path) - 確保 Cloud Run 基礎檢查通過
@app.get("/")
def read_root():
    """
    根路徑，用於基本測試和 Cloud Run 預設的健康檢查。
    """
    port = os.environ.get('PORT', '未設定')
    
    return {
        "message": "後端服務已啟動並運行中。",
        "status": "OK",
        "running_on_port": port
    }


# 2. Swagger專用檢查路徑
@app.get("/health")
def health_check():
    """
    專門檢查點，回傳成功狀態。
    """
    return {"status": "ok"}


from app.models.base import get_db


@app.get('/health/ready')
async def readiness(request: Request, db=Depends(get_db)):
    from app.services.readiness_service import ready
    if await ready(db):
        return JSONResponse({'status': 'ready'}, headers={'Cache-Control': 'no-store'})
    from uuid import uuid4
    return JSONResponse({'status': 'not_ready',
        'request_id': getattr(request.state, 'request_id', None) or str(uuid4())},
        status_code=503, headers={'Cache-Control': 'no-store'})


""" 註冊中介軟體 """
#1. CORS Middleware: 處理跨域請求 (必須保持在 CSP 之前)，可依需求修改 CORS 設定
cookie_options()  # Fail early on unsafe deployment configuration.
app.middleware("http")(browser_security)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token"],
    expose_headers=["X-Request-ID"],
)

# 2. CSP Middleware: 處理內容安全策略
app.add_middleware(CSPMiddleware)

# 註冊路由
app.include_router(auth.router, prefix="/auth", tags=["Auth"])
app.include_router(users.router, prefix="/users", tags=["Users"])
app.include_router(products.router, prefix="/products", tags=["Products"])
app.include_router(orders.router, prefix="/orders", tags=["Orders"])
app.include_router(order_items.router, prefix="/order_items", tags=["Orders"])
app.include_router(upload.router, prefix="/upload", tags=["Upload"])
app.include_router(cart.router, prefix="/cart", tags=["Cart"])
app.include_router(audit_logs.router, prefix="/audit-logs", tags=["Audit"])
from app.core.maintenance_middleware import MaintenanceMiddleware
app.add_middleware(MaintenanceMiddleware)
app.middleware("http")(request_id_middleware)
