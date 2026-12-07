from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.v1.catalogue import _extract_request_context
from app.modules.auth.dependencies import (
    get_current_user,
    get_optional_current_user,
    require_store_manager,
)
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.promotions.dependencies import get_promotion_service
from app.modules.promotions.models import PromotionLifecycleStatus
from app.modules.promotions.schemas import (
    ActivePromotionsListResponse,
    AdminPromotionDetailResponse,
    AdminPromotionListResponse,
    AdminPromotionRedemptionListResponse,
    PromotionCreateRequest,
    PromotionResponse,
    PromotionUpdateRequest,
    PromoValidateRequest,
    PromoValidationResponse,
)
from app.modules.promotions.service import PromotionService

router = APIRouter(prefix="/api/v1/promotions", tags=["promotions"])
admin_router = APIRouter(prefix="/api/v1/admin/promotions", tags=["admin-promotions"])


@admin_router.get(
    "",
    response_model=AdminPromotionListResponse,
    status_code=status.HTTP_200_OK,
    summary="List configured promotions for store administrators",
)
async def list_promotions(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    promotion_service: Annotated[PromotionService, Depends(get_promotion_service)],
    is_active: Annotated[bool | None, Query()] = None,
    lifecycle_status: Annotated[PromotionLifecycleStatus | None, Query(alias="status")] = None,
    code: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminPromotionListResponse:
    return await promotion_service.list_promotions(
        is_active=is_active,
        lifecycle_status=lifecycle_status,
        code_query=code,
        limit=limit,
        offset=offset,
    )


@admin_router.get(
    "/{promotion_id}",
    response_model=AdminPromotionDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect single promotion and aggregate redemption summary",
)
async def get_promotion_detail(
    promotion_id: UUID,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    promotion_service: Annotated[PromotionService, Depends(get_promotion_service)],
) -> AdminPromotionDetailResponse:
    return await promotion_service.get_admin_promotion_detail(promotion_id)


@admin_router.get(
    "/{promotion_id}/redemptions",
    response_model=AdminPromotionRedemptionListResponse,
    status_code=status.HTTP_200_OK,
    summary="List paginated promotion redemptions for store administrators",
)
async def list_promotion_redemptions(
    promotion_id: UUID,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    promotion_service: Annotated[PromotionService, Depends(get_promotion_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminPromotionRedemptionListResponse:
    return await promotion_service.list_admin_promotion_redemptions(
        promotion_id, limit=limit, offset=offset
    )


@admin_router.post(
    "",
    response_model=PromotionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new promotional discount code",
)
async def create_promotion(
    request: Request,
    payload: PromotionCreateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    promotion_service: Annotated[PromotionService, Depends(get_promotion_service)],
) -> PromotionResponse:
    ip_address, request_id = _extract_request_context(request)
    return await promotion_service.create_promotion(
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.patch(
    "/{promotion_id}",
    response_model=PromotionResponse,
    status_code=status.HTTP_200_OK,
    summary="Update an existing promotional discount code",
)
async def update_promotion(
    request: Request,
    promotion_id: UUID,
    payload: PromotionUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    promotion_service: Annotated[PromotionService, Depends(get_promotion_service)],
) -> PromotionResponse:
    ip_address, request_id = _extract_request_context(request)
    return await promotion_service.update_promotion(
        promotion_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@router.get(
    "/active",
    response_model=ActivePromotionsListResponse,
    status_code=status.HTTP_200_OK,
    summary="List live active promotions visible to shoppers",
)
async def list_active_promotions(
    current_user: Annotated[AuthenticatedUserResponse | None, Depends(get_optional_current_user)],
    promotion_service: Annotated[PromotionService, Depends(get_promotion_service)],
) -> ActivePromotionsListResponse:
    return await promotion_service.list_active_promotions_for_customer(
        user_id=current_user.id if current_user is not None else None
    )


@router.post(
    "/validate",
    response_model=PromoValidationResponse,
    status_code=status.HTTP_200_OK,
    summary="Validate a promotion code and preview largest-remainder discount allocation",
)
async def validate_promotion(
    payload: PromoValidateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    promotion_service: Annotated[PromotionService, Depends(get_promotion_service)],
) -> PromoValidationResponse:
    return await promotion_service.validate_promotion_for_user(current_user.id, payload)
