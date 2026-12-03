from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.cart.service import CartService


def get_cart_service(request: Request) -> CartService:
    """Build CartService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return CartService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
