from typing import Annotated

from fastapi import Depends, Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.dependencies import (
    get_payment_gateway,
    get_reconciliation_gateway,
)
from app.modules.checkout.gateway import (
    StripeOperationsGateway,
    StripeReconciliationGateway,
)
from app.modules.payments.reconciliation_service import StripeReconciliationService
from app.modules.payments.refund_service import AdminRefundService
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


def get_admin_refund_service(
    request: Request,
    gateway: Annotated[StripeOperationsGateway, Depends(get_payment_gateway)],
) -> AdminRefundService:
    """Build AdminRefundService wired with SqlAlchemyUnitOfWork and Stripe gateway."""
    session_factory = request.app.state.session_factory
    return AdminRefundService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        payment_gateway=gateway,
    )


def get_reconciliation_service(
    request: Request,
    gateway: Annotated[StripeReconciliationGateway, Depends(get_reconciliation_gateway)],
) -> StripeReconciliationService:
    """Build StripeReconciliationService wired with SqlAlchemyUnitOfWork and gateway."""
    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    return StripeReconciliationService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        gateway=gateway,
        alert_email=settings.reconciliation_alert_email,
    )
