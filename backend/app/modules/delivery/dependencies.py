from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.delivery.service import DeliveryService


def get_delivery_service(request: Request) -> DeliveryService:
    """Build DeliveryService backed by SqlAlchemyUnitOfWork."""
    session_factory = request.app.state.session_factory
    return DeliveryService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
    )
