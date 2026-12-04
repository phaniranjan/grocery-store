from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.v1.catalogue import _extract_request_context
from app.modules.auth.dependencies import require_picker_staff
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.delivery.dependencies import get_delivery_service
from app.modules.delivery.schemas import (
    DeliveryCompleteRequest,
    DeliveryDispatchRequest,
    DeliveryManifestListResponse,
)
from app.modules.delivery.service import DeliveryService
from app.modules.orders.models import DeliveryFulfilmentStatus, OrderStatus
from app.modules.orders.schemas import OrderDetailResponse

admin_router = APIRouter(prefix="/api/v1/admin/deliveries", tags=["admin-deliveries"])


@admin_router.get(
    "/manifest",
    response_model=DeliveryManifestListResponse,
    status_code=status.HTTP_200_OK,
    summary="List route-ordered home delivery manifest filtered by slot or status",
)
async def list_delivery_manifest(
    _: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    delivery_service: Annotated[DeliveryService, Depends(get_delivery_service)],
    slot_id: Annotated[UUID | None, Query()] = None,
    delivery_status: Annotated[DeliveryFulfilmentStatus | None, Query()] = None,
    order_status: Annotated[OrderStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DeliveryManifestListResponse:
    return await delivery_service.get_manifest(
        slot_id=slot_id,
        delivery_status=delivery_status,
        order_status=order_status,
        limit=limit,
        offset=offset,
    )


@admin_router.patch(
    "/{order_id}/dispatch",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Assign driver and dispatch a PACKED delivery order (or retry after failure)",
)
async def dispatch_delivery_order(
    request: Request,
    order_id: UUID,
    payload: DeliveryDispatchRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    delivery_service: Annotated[DeliveryService, Depends(get_delivery_service)],
) -> OrderDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await delivery_service.dispatch_order(
        order_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.patch(
    "/{order_id}/complete",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Record final DELIVERED confirmation or FAILED attempt for an active delivery",
)
async def complete_delivery_order(
    request: Request,
    order_id: UUID,
    payload: DeliveryCompleteRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    delivery_service: Annotated[DeliveryService, Depends(get_delivery_service)],
) -> OrderDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await delivery_service.complete_order(
        order_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )
