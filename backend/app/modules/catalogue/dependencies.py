from fastapi import Request

from app.config import Settings
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.catalogue.service import CatalogueService
from app.modules.catalogue.storage_factory import build_media_storage_provider


def get_catalogue_service(request: Request) -> CatalogueService:
    """Build CatalogueService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    storage = getattr(request.app.state, "media_storage", None) or build_media_storage_provider(
        settings
    )
    return CatalogueService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        media_storage=storage,
        max_image_upload_bytes=settings.media_max_upload_bytes,
    )
