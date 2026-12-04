from typing import Annotated

from fastapi import Depends, Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.dependencies import get_payment_gateway
from app.modules.checkout.gateway import StripeOperationsGateway
from app.modules.orders.service import OrdersService


def get_orders_service(
    request: Request,
    gateway: Annotated[StripeOperationsGateway, Depends(get_payment_gateway)],
) -> OrdersService:
    """Build OrdersService backed by SqlAlchemyUnitOfWork and StripeOperationsGateway."""
    session_factory = request.app.state.session_factory
    return OrdersService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        payment_gateway=gateway,
    )
