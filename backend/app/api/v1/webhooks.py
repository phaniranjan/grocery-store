from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, status

from app.modules.payments.dependencies import get_payment_lifecycle_service
from app.modules.payments.schemas import StripeWebhookAckResponse
from app.modules.payments.service import PaymentLifecycleService

router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])


@router.post(
    "/stripe",
    response_model=StripeWebhookAckResponse,
    status_code=status.HTTP_200_OK,
    summary="Verify Stripe-Signature on raw body and process Stripe payment/refund webhooks",
)
async def handle_stripe_webhook(
    request: Request,
    payment_service: Annotated[PaymentLifecycleService, Depends(get_payment_lifecycle_service)],
    stripe_signature: Annotated[str | None, Header(alias="Stripe-Signature")] = None,
) -> StripeWebhookAckResponse:
    raw_body = await request.body()
    return await payment_service.process_stripe_webhook(
        raw_body=raw_body,
        signature_header=stripe_signature,
    )
