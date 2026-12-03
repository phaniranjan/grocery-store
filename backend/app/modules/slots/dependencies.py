from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.slots.service import SlotService


def get_slot_service(request: Request) -> SlotService:
    """Build SlotService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return SlotService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
