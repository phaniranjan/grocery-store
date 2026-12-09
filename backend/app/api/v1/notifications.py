from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.v1.catalogue import _extract_request_context
from app.modules.auth.dependencies import get_current_user, require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.notifications.dependencies import (
    get_customer_notification_service,
    get_device_notification_service,
)
from app.modules.notifications.models import NotificationCategory, NotificationStatus
from app.modules.notifications.schemas import (
    AdminNotificationDetailResponse,
    AdminNotificationListResponse,
    AdminNotificationRetryResponse,
    CustomerNotificationHistoryResponse,
    DeviceTokenResponse,
    MarketingConsentActionRequest,
    NotificationPreferencesResponse,
    RegisterDeviceTokenRequest,
    UpdateNotificationPreferencesRequest,
)
from app.modules.notifications.service import (
    CustomerNotificationService,
    DeviceNotificationService,
)

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])
admin_router = APIRouter(prefix="/api/v1/admin/notifications", tags=["admin-notifications"])


@router.get(
    "/preferences",
    response_model=NotificationPreferencesResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve authenticated customer notification preferences and marketing consent",
)
async def get_notification_preferences(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[CustomerNotificationService, Depends(get_customer_notification_service)],
) -> NotificationPreferencesResponse:
    return await service.get_customer_preferences(current_user.id)


@router.patch(
    "/preferences",
    response_model=NotificationPreferencesResponse,
    status_code=status.HTTP_200_OK,
    summary="Update email notification preference and/or marketing consent",
)
async def update_notification_preferences(
    request: Request,
    payload: UpdateNotificationPreferencesRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[CustomerNotificationService, Depends(get_customer_notification_service)],
) -> NotificationPreferencesResponse:
    ip_address, request_id = _extract_request_context(request)
    return await service.update_customer_preferences(
        current_user.id,
        payload,
        ip_address=ip_address,
        request_id=request_id,
    )


@router.post(
    "/consent",
    response_model=NotificationPreferencesResponse,
    status_code=status.HTTP_200_OK,
    summary="Record explicit customer marketing consent or withdrawal",
)
async def record_marketing_consent(
    request: Request,
    payload: MarketingConsentActionRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[CustomerNotificationService, Depends(get_customer_notification_service)],
) -> NotificationPreferencesResponse:
    ip_address, request_id = _extract_request_context(request)
    return await service.record_marketing_consent(
        current_user.id,
        payload,
        ip_address=ip_address,
        request_id=request_id,
    )


@router.get(
    "/history",
    response_model=CustomerNotificationHistoryResponse,
    status_code=status.HTTP_200_OK,
    summary="List authenticated customer's notification history",
)
async def list_customer_notification_history(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[CustomerNotificationService, Depends(get_customer_notification_service)],
    category: Annotated[NotificationCategory | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CustomerNotificationHistoryResponse:
    return await service.list_customer_notifications(
        current_user.id,
        category=category,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/devices",
    response_model=DeviceTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Register or refresh an FCM device token",
)
async def register_device_token(
    payload: RegisterDeviceTokenRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[DeviceNotificationService, Depends(get_device_notification_service)],
) -> DeviceTokenResponse:
    return await service.register_device(current_user.id, payload)


@router.delete(
    "/devices/{token}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Deregister an FCM device token on logout",
)
async def deregister_device_token(
    token: str,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[DeviceNotificationService, Depends(get_device_notification_service)],
) -> None:
    await service.deregister_device(current_user.id, token)


@admin_router.get(
    "",
    response_model=AdminNotificationListResponse,
    status_code=status.HTTP_200_OK,
    summary="List notification delivery statuses and operational queue counts",
)
async def list_admin_notifications(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[CustomerNotificationService, Depends(get_customer_notification_service)],
    status_filter: Annotated[NotificationStatus | None, Query(alias="status")] = None,
    category: Annotated[NotificationCategory | None, Query()] = None,
    event_type: Annotated[str | None, Query(max_length=64)] = None,
    order_id: Annotated[UUID | None, Query()] = None,
    customer_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminNotificationListResponse:
    return await service.list_admin_notifications(
        status=status_filter,
        category=category,
        event_type=event_type,
        order_id=order_id,
        customer_id=customer_id,
        limit=limit,
        offset=offset,
    )


@admin_router.get(
    "/{notification_id}",
    response_model=AdminNotificationDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect a notification's delivery attempts and linked outbox job state",
)
async def get_admin_notification_detail(
    notification_id: UUID,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[CustomerNotificationService, Depends(get_customer_notification_service)],
) -> AdminNotificationDetailResponse:
    return await service.get_admin_notification_detail(notification_id)


@admin_router.post(
    "/{notification_id}/retry",
    response_model=AdminNotificationRetryResponse,
    status_code=status.HTTP_200_OK,
    summary="Safely requeue a failed or dead-lettered notification for delivery",
)
async def retry_admin_notification(
    notification_id: UUID,
    request: Request,
    actor: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[CustomerNotificationService, Depends(get_customer_notification_service)],
) -> AdminNotificationRetryResponse:
    ip_address, request_id = _extract_request_context(request)
    return await service.retry_admin_notification(
        notification_id,
        actor_user_id=actor.id,
        actor_role=actor.role.value,
        ip_address=ip_address,
        request_id=request_id,
    )
