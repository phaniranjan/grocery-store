from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.promotions.service import PromotionService


def get_promotion_service(request: Request) -> PromotionService:
    """Build PromotionService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return PromotionService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
