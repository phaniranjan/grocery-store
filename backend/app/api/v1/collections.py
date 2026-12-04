from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.v1.catalogue import _extract_request_context
from app.modules.auth.dependencies import require_picker_staff
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.collection.dependencies import get_collection_service
from app.modules.collection.schemas import (
    CollectionHandoverRequest,
    CollectionQueueListResponse,
    CollectionReadyRequest,
)
from app.modules.collection.service import CollectionService
from app.modules.orders.models import CollectionFulfilmentStatus, OrderStatus
from app.modules.orders.schemas import OrderDetailResponse

admin_router = APIRouter(prefix="/api/v1/admin/collections", tags=["admin-collections"])


@admin_router.get(
    "",
    response_model=CollectionQueueListResponse,
    status_code=status.HTTP_200_OK,
    summary="List Click & Collect orders filtered by slot, staging status, or pickup code",
)
async def list_collections(
    _: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    collection_service: Annotated[CollectionService, Depends(get_collection_service)],
    slot_id: Annotated[UUID | None, Query()] = None,
    collection_status: Annotated[CollectionFulfilmentStatus | None, Query()] = None,
    order_status: Annotated[OrderStatus | None, Query()] = None,
    pickup_code: Annotated[str | None, Query(max_length=12)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CollectionQueueListResponse:
    return await collection_service.list_collections(
        slot_id=slot_id,
        collection_status=collection_status,
        order_status=order_status,
        pickup_code=pickup_code,
        limit=limit,
        offset=offset,
    )


@admin_router.patch(
    "/{order_id}/ready",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Assign staging zone, mark PACKED collection order READY, and notify customer",
)
async def mark_collection_ready(
    request: Request,
    order_id: UUID,
    payload: CollectionReadyRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    collection_service: Annotated[CollectionService, Depends(get_collection_service)],
) -> OrderDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await collection_service.mark_ready(
        order_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "/{order_id}/collect",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify pickup_code and complete Click & Collect handover",
)
async def collect_order_handover(
    request: Request,
    order_id: UUID,
    payload: CollectionHandoverRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    collection_service: Annotated[CollectionService, Depends(get_collection_service)],
) -> OrderDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await collection_service.collect_order(
        order_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )
