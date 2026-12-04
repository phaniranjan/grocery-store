from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.collection.service import CollectionService


def get_collection_service(request: Request) -> CollectionService:
    """Build CollectionService backed by SqlAlchemyUnitOfWork."""
    session_factory = request.app.state.session_factory
    return CollectionService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
    )
