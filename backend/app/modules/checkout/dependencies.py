from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.gateway import DeferredPaymentGateway, PaymentInitiationGateway
from app.modules.checkout.service import CheckoutService


def get_payment_gateway(request: Request) -> PaymentInitiationGateway:
    """Resolve the Phase B payment initiation gateway for the active environment."""
    settings = request.app.state.settings
    return DeferredPaymentGateway(app_env=settings.app_env)


def get_checkout_service(request: Request) -> CheckoutService:
    """Build CheckoutService backed by SqlAlchemyUnitOfWork and PaymentInitiationGateway."""
    session_factory = request.app.state.session_factory
    gateway = get_payment_gateway(request)
    return CheckoutService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        payment_gateway=gateway,
    )
