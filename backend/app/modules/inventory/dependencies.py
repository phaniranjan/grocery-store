from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.inventory.service import InventoryService


def get_inventory_service(request: Request) -> InventoryService:
    """Build InventoryService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return InventoryService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
