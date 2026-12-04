from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, status

from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.checkout.dependencies import get_checkout_service
from app.modules.checkout.schemas import (
    CheckoutConfirmRequest,
    CheckoutConfirmResponse,
    CheckoutPaymentConfigResponse,
    CheckoutPreviewRequest,
    CheckoutPreviewResponse,
)
from app.modules.checkout.service import CheckoutService

router = APIRouter(prefix="/api/v1/checkout", tags=["checkout"])


@router.get(
    "/config",
    response_model=CheckoutPaymentConfigResponse,
    status_code=status.HTTP_200_OK,
    summary="Return non-secret runtime checkout payment configuration for storefront clients",
)
async def get_checkout_payment_config(
    request: Request,
    _: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
) -> CheckoutPaymentConfigResponse:
    settings = request.app.state.settings
    if settings.stripe_secret_key.strip():
        pub_key = settings.stripe_publishable_key.strip() or None
        return CheckoutPaymentConfigResponse(
            payment_mode="STRIPE",
            stripe_publishable_key=pub_key,
            local_simulation_enabled=False,
        )
    if settings.app_env == "local" and settings.enable_local_payment_simulation:
        return CheckoutPaymentConfigResponse(
            payment_mode="LOCAL_SIMULATED",
            stripe_publishable_key=None,
            local_simulation_enabled=True,
        )
    return CheckoutPaymentConfigResponse(
        payment_mode="UNCONFIGURED",
        stripe_publishable_key=None,
        local_simulation_enabled=False,
    )


@router.post(
    "/preview",
    response_model=CheckoutPreviewResponse,
    status_code=status.HTTP_200_OK,
    summary="Validate tax confirmation, cart, Eircode, slot, promo, and quote authoritative totals",
)
async def preview_checkout(
    payload: CheckoutPreviewRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    checkout_service: Annotated[CheckoutService, Depends(get_checkout_service)],
) -> CheckoutPreviewResponse:
    return await checkout_service.preview_checkout(current_user.id, payload)


@router.post(
    "/confirm",
    response_model=CheckoutConfirmResponse,
    status_code=status.HTTP_201_CREATED,
    summary=(
        "Idempotently create a PENDING_PAYMENT order, acquire slot/stock holds in global lock "
        "order, and initiate a pending payment intent"
    ),
)
async def confirm_checkout(
    payload: CheckoutConfirmRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    checkout_service: Annotated[CheckoutService, Depends(get_checkout_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> CheckoutConfirmResponse:
    return await checkout_service.confirm_checkout(
        current_user.id,
        payload,
        idempotency_key=idempotency_key,
    )
