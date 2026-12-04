from typing import Annotated

from fastapi import Depends, Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.dependencies import get_payment_gateway
from app.modules.checkout.gateway import StripeOperationsGateway
from app.modules.payments.service import PaymentLifecycleService


def get_payment_lifecycle_service(
    request: Request,
    gateway: Annotated[StripeOperationsGateway, Depends(get_payment_gateway)],
) -> PaymentLifecycleService:
    """Build PaymentLifecycleService wired with Stripe gateway and webhook config."""
    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    return PaymentLifecycleService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        gateway=gateway,
        webhook_secret=settings.stripe_webhook_secret,
        webhook_tolerance_seconds=settings.stripe_webhook_tolerance_seconds,
    )
