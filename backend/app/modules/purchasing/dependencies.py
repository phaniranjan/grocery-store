from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.purchasing.service import PurchasingService


def get_purchasing_service(request: Request) -> PurchasingService:
    """Build PurchasingService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return PurchasingService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
