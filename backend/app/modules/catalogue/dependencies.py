from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.catalogue.service import CatalogueService


def get_catalogue_service(request: Request) -> CatalogueService:
    """Build CatalogueService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    return CatalogueService(uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory))
