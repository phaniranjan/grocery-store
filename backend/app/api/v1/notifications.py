from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.notifications.dependencies import get_device_notification_service
from app.modules.notifications.schemas import (
    DeviceTokenResponse,
    RegisterDeviceTokenRequest,
)
from app.modules.notifications.service import DeviceNotificationService

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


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
