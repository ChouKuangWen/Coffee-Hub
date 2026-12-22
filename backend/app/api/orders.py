# app/api/orders.py
from fastapi import APIRouter, Depends, Request, BackgroundTasks, HTTPException, Response, Cookie, Query, Path
from sqlalchemy.exc import SQLAlchemyError
from uuid import UUID
from typing import Annotated
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import get_db
from app.dependencies import get_current_user_from_cookie
from app.models.users import Users

from app.schemas.orders import (
    OrderCreate,
    CheckoutDetail, CheckoutResult, OrderDetail, LegacySalesView, OrderQueryPage, CheckoutSummary, SpecialCancelResult,
    CancellationCreate, CancellationReview, CancellationRead,
    OrderUpdateStatus,
    OrderMessageResponse
)

from app.services.order_service import (
    request_cancellation, get_cancellations, review_cancellation, special_cancel,
    create_order_service,
    get_checkout_result,
    update_order_status_service,
    delete_order_service
)

from app.core.rate_limit import limiter
from app.services.order_query_service import query_orders, query_detail, validate_query

router = APIRouter()


async def checkout_user(request: Request, access_token: str | None = Cookie(default=None),
                        db: AsyncSession = Depends(get_db)):
    try:
        return await get_current_user_from_cookie(request, access_token, db)
    except SQLAlchemyError:
        from app.services.order_service import checkout_error, _checkout_rollback
        await _checkout_rollback(db)
        raise checkout_error(503, 'CHECKOUT_RESULT_UNKNOWN', '目前無法確認結帳結果或身分，請稍後再試') from None

# CREATE ORDER
@router.post("/", response_model=CheckoutDetail, status_code=201)
@limiter.limit("5/minute")
async def create_new_order(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    order: OrderCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Users = Depends(checkout_user)
):
    if request.query_params:
        raise HTTPException(status_code=422, detail='Unexpected query parameters')
    result = await create_order_service(
        db, request, background_tasks, current_user, order
    )
    response.status_code = 200 if result.replayed else 201
    return result


@router.get('/checkout-result/{checkout_key}', response_model=CheckoutResult)
@limiter.limit('30/minute')
async def read_checkout_result(request: Request, checkout_key: UUID,
                               db: AsyncSession = Depends(get_db),
                               current_user: Users = Depends(checkout_user)):
    if request.query_params or await request.body():
        raise HTTPException(status_code=422, detail='Unexpected query or request body')
    return await get_checkout_result(db, request, current_user, checkout_key)

# 依角色分開驗證買家、Seller 與 Admin 的查詢。
@router.get("/user/{user_id}", response_model=OrderQueryPage)
@limiter.limit("30/minute")
async def read_user_orders(request: Request, user_id: int = Path(gt=0),
    page: int = Query(1, ge=1), limit: int = Query(25, ge=1, le=100),
    db: AsyncSession = Depends(get_db), current_user: Users = Depends(get_current_user_from_cookie)):
    await validate_query(request, {'page', 'limit'})
    return await query_orders(db, request, current_user, 'buyer', page, limit, user_id)


@router.get("/seller", response_model=OrderQueryPage)
@limiter.limit("30/minute")
async def read_seller_orders(request: Request, page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=100), db: AsyncSession = Depends(get_db),
    current_user: Users = Depends(get_current_user_from_cookie)):
    await validate_query(request, {'page', 'limit'})
    return await query_orders(db, request, current_user, 'sales', page, limit)


@router.get("/all", response_model=OrderQueryPage)
@limiter.limit("30/minute")
async def read_all_orders(request: Request, page: int = Query(1, ge=1),
    limit: int = Query(25, ge=1, le=100), db: AsyncSession = Depends(get_db),
    current_user: Users = Depends(get_current_user_from_cookie)):
    await validate_query(request, {'page', 'limit'})
    return await query_orders(db, request, current_user, 'admin', page, limit)


@router.get("/{order_id}", response_model=OrderDetail | LegacySalesView)
@limiter.limit("30/minute")
async def read_order(request: Request, order_id: int = Path(gt=0), sales: bool = False,
    db: AsyncSession = Depends(get_db), current_user: Users = Depends(get_current_user_from_cookie)):
    await validate_query(request, {'sales'})
    return await query_detail(db, request, current_user, order_id, sales)

@router.patch("/{order_id}/status", response_model=CheckoutSummary)
@limiter.limit("20/minute")
async def update_status(
    request: Request,
    background_tasks: BackgroundTasks,
    order_id: Annotated[int, Path(gt=0)],
    status_update: OrderUpdateStatus,
    db: AsyncSession = Depends(get_db),
    current_user: Users = Depends(get_current_user_from_cookie)
):
    updated_order = await update_order_status_service(
        db, request, background_tasks, current_user, order_id, status_update
    )
    return updated_order

# 刪除
@router.delete("/{order_id}", response_model=OrderMessageResponse)
@limiter.limit("10/minute")
async def delete_order(
    request: Request,
    background_tasks: BackgroundTasks,
    order_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Users = Depends(get_current_user_from_cookie)
):
    return await delete_order_service(
        db, request, background_tasks, current_user, order_id
    )


@router.post("/{order_id}/cancellation-requests", response_model=CancellationRead, status_code=201)
@limiter.limit("10/minute")
async def create_cancellation(request: Request, order_id: Annotated[int, Path(gt=0)], data: CancellationCreate,
                              db: AsyncSession = Depends(get_db),
                              current_user: Users = Depends(get_current_user_from_cookie)):
    return await request_cancellation(db, request, current_user, order_id, data)


@router.get("/{order_id}/cancellation-requests", response_model=list[CancellationRead])
@limiter.limit("30/minute")
async def read_cancellations(request: Request, order_id: Annotated[int, Path(gt=0)], db: AsyncSession = Depends(get_db),
                             current_user: Users = Depends(get_current_user_from_cookie)):
    await validate_query(request, set())
    return await get_cancellations(db, request, current_user, order_id)


@router.patch("/cancellation-requests/{cancellation_id}", response_model=CancellationRead)
@limiter.limit("20/minute")
async def review_cancellation_api(request: Request, cancellation_id: Annotated[int, Path(gt=0)], data: CancellationReview,
                                  db: AsyncSession = Depends(get_db),
                                  current_user: Users = Depends(get_current_user_from_cookie)):
    return await review_cancellation(db, request, current_user, cancellation_id, data)


@router.post('/{order_id}/special-cancel', response_model=SpecialCancelResult)
@limiter.limit('10/minute')
async def special_cancel_api(request: Request, data: CancellationCreate, order_id: int = Path(gt=0),
                             db: AsyncSession = Depends(get_db),
                             current_user: Users = Depends(get_current_user_from_cookie)):
    return await special_cancel(db, request, current_user, order_id, data)
