from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.v1.catalogue import _extract_request_context
from app.modules.auth.dependencies import require_admin, require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.catalogue.schemas import ProductResponse
from app.modules.pricing_vat.dependencies import get_pricing_vat_service
from app.modules.pricing_vat.schemas import (
    ProductPriceUpdateRequest,
    StoreSettingsResponse,
    StoreSettingsUpdateRequest,
    TaxCategoryCreateRequest,
    TaxCategoryResponse,
    TaxCategoryUpdateRequest,
)
from app.modules.pricing_vat.service import PricingVatService

admin_router = APIRouter(prefix="/api/v1/admin", tags=["admin-pricing-vat"])


@admin_router.get(
    "/tax-categories",
    response_model=list[TaxCategoryResponse],
    status_code=status.HTTP_200_OK,
    summary="List configured Irish VAT categories",
)
async def list_tax_categories(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    pricing_service: Annotated[PricingVatService, Depends(get_pricing_vat_service)],
    active_only: Annotated[bool, Query()] = False,
) -> list[TaxCategoryResponse]:
    return await pricing_service.list_tax_categories(active_only=active_only)


@admin_router.post(
    "/tax-categories",
    response_model=TaxCategoryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a configurable VAT category",
)
async def create_tax_category(
    request: Request,
    payload: TaxCategoryCreateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_admin)],
    pricing_service: Annotated[PricingVatService, Depends(get_pricing_vat_service)],
) -> TaxCategoryResponse:
    ip_address, request_id = _extract_request_context(request)
    return await pricing_service.create_tax_category(
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.patch(
    "/tax-categories/{tax_category_id}",
    response_model=TaxCategoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a configurable VAT category",
)
async def update_tax_category(
    request: Request,
    tax_category_id: UUID,
    payload: TaxCategoryUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_admin)],
    pricing_service: Annotated[PricingVatService, Depends(get_pricing_vat_service)],
) -> TaxCategoryResponse:
    ip_address, request_id = _extract_request_context(request)
    return await pricing_service.update_tax_category(
        tax_category_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.put(
    "/products/{product_id}/price",
    response_model=ProductResponse,
    status_code=status.HTTP_200_OK,
    summary="Update product price, DRS deposit, and VAT category",
)
async def update_product_price(
    request: Request,
    product_id: UUID,
    payload: ProductPriceUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    pricing_service: Annotated[PricingVatService, Depends(get_pricing_vat_service)],
) -> ProductResponse:
    ip_address, request_id = _extract_request_context(request)
    return await pricing_service.update_product_price(
        product_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.get(
    "/settings",
    response_model=StoreSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get store commercial fees and configurable tax settings",
)
async def get_store_settings(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    pricing_service: Annotated[PricingVatService, Depends(get_pricing_vat_service)],
) -> StoreSettingsResponse:
    return await pricing_service.get_store_settings()


@admin_router.patch(
    "/settings",
    response_model=StoreSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Update store commercial fees and tax confirmation settings",
)
async def update_store_settings(
    request: Request,
    payload: StoreSettingsUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_admin)],
    pricing_service: Annotated[PricingVatService, Depends(get_pricing_vat_service)],
) -> StoreSettingsResponse:
    ip_address, request_id = _extract_request_context(request)
    return await pricing_service.update_store_settings(
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )
