from typing import Annotated

from fastapi import Depends, Request

from app.config import Settings
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.gateway import (
    DeferredPaymentGateway,
    LocalSimulatedPaymentGateway,
    StripeHttpPaymentGateway,
    StripeOperationsGateway,
    StripeReconciliationGateway,
)
from app.modules.checkout.service import CheckoutService


def build_payment_gateway(settings: Settings) -> StripeOperationsGateway:
    """Resolve Stripe gateway, explicit APP_ENV='local' simulation, or fail-closed stub."""
    if settings.stripe_secret_key.strip():
        return StripeHttpPaymentGateway(
            secret_key=settings.stripe_secret_key,
            base_url=settings.stripe_api_base_url,
            timeout_seconds=settings.stripe_timeout_seconds,
        )
    if settings.app_env == "local" and settings.enable_local_payment_simulation:
        return LocalSimulatedPaymentGateway(app_env=settings.app_env)
    return DeferredPaymentGateway(app_env=settings.app_env)


def build_reconciliation_gateway(settings: Settings) -> StripeReconciliationGateway:
    """Resolve the read-only Stripe reconciliation list gateway."""
    if settings.stripe_secret_key:
        return StripeHttpPaymentGateway(
            secret_key=settings.stripe_secret_key,
            base_url=settings.stripe_api_base_url,
            timeout_seconds=settings.stripe_timeout_seconds,
        )
    return DeferredPaymentGateway(app_env=settings.app_env)


def get_payment_gateway(request: Request) -> StripeOperationsGateway:
    """Resolve the Stripe REST gateway (or app-scoped local simulator) for an HTTP request."""
    settings = request.app.state.settings
    if (
        not settings.stripe_secret_key.strip()
        and settings.app_env == "local"
        and settings.enable_local_payment_simulation
    ):
        cached = getattr(request.app.state, "local_simulated_gateway", None)
        if not isinstance(cached, LocalSimulatedPaymentGateway):
            cached = LocalSimulatedPaymentGateway(app_env=settings.app_env)
            request.app.state.local_simulated_gateway = cached
        return cached
    return build_payment_gateway(settings)


def get_reconciliation_gateway(request: Request) -> StripeReconciliationGateway:
    """Resolve the read-only Stripe reconciliation gateway for an HTTP request."""
    return build_reconciliation_gateway(request.app.state.settings)


def get_checkout_service(
    request: Request,
    gateway: Annotated[StripeOperationsGateway, Depends(get_payment_gateway)],
) -> CheckoutService:
    """Build CheckoutService backed by SqlAlchemyUnitOfWork and PaymentInitiationGateway."""
    session_factory = request.app.state.session_factory
    return CheckoutService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        payment_gateway=gateway,
    )
