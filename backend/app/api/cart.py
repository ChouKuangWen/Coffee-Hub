from fastapi import APIRouter, Depends, HTTPException, Request, Path
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.base import get_db
from app.schemas.cart import CartItemCreate, CartItemRead, CartItemUpdate, CartResponse
from app.dependencies import get_current_user_from_cookie
from app.core.rate_limit import limiter
from app.services import cart_service

router = APIRouter()


async def _inputs(request, *, body=False):
    if request.query_params or (not body and await request.body()):
        raise HTTPException(status_code=422, detail="Unexpected query or request body")


@router.get("", response_model=CartResponse)
@limiter.limit("30/minute")
async def read_cart(request: Request, db: AsyncSession = Depends(get_db),
                    current_user=Depends(get_current_user_from_cookie)):
    await _inputs(request)
    return await cart_service.read_cart(db, request, current_user)


@router.post("", response_model=CartItemRead, status_code=201)
@limiter.limit("20/minute")
async def add_to_cart(request: Request, item_in: CartItemCreate,
                      db: AsyncSession = Depends(get_db), current_user=Depends(get_current_user_from_cookie)):
    await _inputs(request, body=True)
    return await cart_service.change_cart(db, request, current_user, data=item_in)


@router.patch("/{cart_item_id}", response_model=CartItemRead)
@limiter.limit("30/minute")
async def update_cart_item(request: Request, item_update: CartItemUpdate, cart_item_id: int = Path(..., gt=0),
                           db: AsyncSession = Depends(get_db), current_user=Depends(get_current_user_from_cookie)):
    await _inputs(request, body=True)
    return await cart_service.change_cart(db, request, current_user, data=item_update, cart_item_id=cart_item_id)


@router.delete("/{cart_item_id}", status_code=204)
@limiter.limit("30/minute")
async def delete_cart_item(request: Request, cart_item_id: int = Path(..., gt=0), db: AsyncSession = Depends(get_db),
                           current_user=Depends(get_current_user_from_cookie)):
    await _inputs(request)
    await cart_service.change_cart(db, request, current_user, cart_item_id=cart_item_id, remove=True)
