from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, Request, Query, Path, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from app.schemas.products import (ProductCreate, ProductRead, ProductUpdate, PublicProduct,
    ProductPublicResponse, ProductDashboardResponse, ProductPageQuery, ProductPublicQuery)
from app.services.product_service import (get_public_products_service, get_dashboard_products_service,
    get_product_service, create_product_service, update_product_service, delete_product_service)
from app.models.base import get_db
from app.dependencies import get_current_user_from_cookie
from app.core.rate_limit import limiter

router = APIRouter()


async def validate_request(request, *, query=False, body=False):
    if (not query and request.query_params) or (not body and await request.body()):
        raise HTTPException(status_code=422, detail="Unexpected query or request body")


@router.get("", response_model=ProductPublicResponse)
@limiter.limit("60/minute")
async def read_all_products(request: Request, filters: Annotated[ProductPublicQuery, Query()],
                            db: AsyncSession = Depends(get_db)):
    await validate_request(request, query=True)
    products, total = await get_public_products_service(db, **filters.model_dump())
    return dict(items=[PublicProduct.model_validate(p) for p in products], total=total,
                page=filters.page, limit=filters.limit)


@router.get("/dashboard", response_model=ProductDashboardResponse)
@limiter.limit("30/minute")
async def read_dashboard_products(request: Request, pagination: Annotated[ProductPageQuery, Query()],
        db: AsyncSession = Depends(get_db), current_user=Depends(get_current_user_from_cookie)):
    await validate_request(request, query=True)
    products, total = await get_dashboard_products_service(db, current_user, request=request, **pagination.model_dump())
    return dict(items=products, total=total, page=pagination.page, limit=pagination.limit)


@router.get("/{product_id}", response_model=PublicProduct)
@limiter.limit("100/minute")
async def read_product(request: Request, product_id: int = Path(..., gt=0), db: AsyncSession = Depends(get_db)):
    await validate_request(request)
    return PublicProduct.model_validate(await get_product_service(db, product_id))


@router.post("/", response_model=ProductRead, status_code=201)
@limiter.limit("10/minute")
async def create_product(request: Request, background_tasks: BackgroundTasks, product: ProductCreate,
        db: AsyncSession = Depends(get_db), current_user=Depends(get_current_user_from_cookie)):
    await validate_request(request, body=True)
    return await create_product_service(db, request, background_tasks, current_user, product)


@router.patch("/{product_id}", response_model=ProductRead)
@limiter.limit("20/minute")
async def update_product(request: Request, background_tasks: BackgroundTasks, product: ProductUpdate,
        product_id: int = Path(..., gt=0), db: AsyncSession = Depends(get_db),
        current_user=Depends(get_current_user_from_cookie)):
    await validate_request(request, body=True)
    return await update_product_service(db, request, background_tasks, current_user, product_id, product)


@router.delete("/{product_id}", status_code=204)
@limiter.limit("5/minute")
async def delete_product(request: Request, background_tasks: BackgroundTasks, product_id: int = Path(..., gt=0),
        db: AsyncSession = Depends(get_db), current_user=Depends(get_current_user_from_cookie)):
    await validate_request(request)
    await delete_product_service(db, request, background_tasks, current_user, product_id)
