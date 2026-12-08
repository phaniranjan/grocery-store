from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.loyalty.service import LoyaltyService


def get_loyalty_service(request: Request) -> LoyaltyService:
    """Build LoyaltyService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return LoyaltyService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
