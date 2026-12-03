from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.cart.dependencies import get_cart_service
from app.modules.cart.schemas import (
    CartItemAddRequest,
    CartItemUpdateRequest,
    CartMergeRequest,
    CartMergeResponse,
    CartResponse,
)
from app.modules.cart.service import CartService
from app.modules.promotions.schemas import CartPromoApplyRequest

router = APIRouter(prefix="/api/v1/cart", tags=["cart"])


@router.get(
    "",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Get hydrated customer cart with live prices, VAT, DRS deposits, and warnings",
)
async def get_cart(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    cart_service: Annotated[CartService, Depends(get_cart_service)],
) -> CartResponse:
    return await cart_service.get_cart(current_user.id)


@router.post(
    "/items",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Add or increment an item in the customer cart",
)
async def add_cart_item(
    payload: CartItemAddRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    cart_service: Annotated[CartService, Depends(get_cart_service)],
) -> CartResponse:
    return await cart_service.add_item(current_user.id, payload)


@router.patch(
    "/items/{product_id}",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Update quantity or substitution preference for an item in the cart",
)
async def update_cart_item(
    product_id: UUID,
    payload: CartItemUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    cart_service: Annotated[CartService, Depends(get_cart_service)],
) -> CartResponse:
    return await cart_service.update_item(current_user.id, product_id, payload)


@router.delete(
    "/items/{product_id}",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Remove an item from the customer cart",
)
async def remove_cart_item(
    product_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    cart_service: Annotated[CartService, Depends(get_cart_service)],
) -> CartResponse:
    return await cart_service.remove_item(current_user.id, product_id)


@router.delete(
    "",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Clear all items from the customer cart",
)
async def clear_cart(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    cart_service: Annotated[CartService, Depends(get_cart_service)],
) -> CartResponse:
    return await cart_service.clear_cart(current_user.id)


@router.post(
    "/merge",
    response_model=CartMergeResponse,
    status_code=status.HTTP_200_OK,
    summary="Merge local guest cart items into the authenticated customer cart",
)
async def merge_guest_cart(
    payload: CartMergeRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    cart_service: Annotated[CartService, Depends(get_cart_service)],
) -> CartMergeResponse:
    return await cart_service.merge_guest_items(current_user.id, payload)


@router.post(
    "/promo",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Validate and apply a promotional discount code to the customer cart",
)
async def apply_cart_promo(
    payload: CartPromoApplyRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    cart_service: Annotated[CartService, Depends(get_cart_service)],
) -> CartResponse:
    return await cart_service.apply_promo(current_user.id, payload.code)


@router.delete(
    "/promo",
    response_model=CartResponse,
    status_code=status.HTTP_200_OK,
    summary="Remove any applied promotional code from the customer cart",
)
async def remove_cart_promo(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    cart_service: Annotated[CartService, Depends(get_cart_service)],
) -> CartResponse:
    return await cart_service.remove_promo(current_user.id)
