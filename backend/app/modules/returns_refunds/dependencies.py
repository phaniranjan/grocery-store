from typing import Annotated

from fastapi import Depends, Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.dependencies import get_payment_gateway
from app.modules.checkout.gateway import StripeOperationsGateway
from app.modules.returns_refunds.service import ReturnsRefundsService


def get_returns_refunds_service(
    request: Request,
    gateway: Annotated[StripeOperationsGateway, Depends(get_payment_gateway)],
) -> ReturnsRefundsService:
    """Build ReturnsRefundsService backed by PostgreSQL UoW and Stripe operations gateway."""
    session_factory = request.app.state.session_factory
    return ReturnsRefundsService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        payment_gateway=gateway,
    )
