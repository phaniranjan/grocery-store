from fastapi import Request

from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.catalogue.service import CatalogueService
from app.modules.catalogue.storage import LocalMediaStorageProvider


def get_catalogue_service(request: Request) -> CatalogueService:
    """Build CatalogueService backed by the application's async session factory."""
    session_factory = request.app.state.session_factory
    settings = getattr(request.app.state, "settings", None)
    media_root = getattr(settings, "media_local_root", None) if settings is not None else None
    max_bytes = (
        getattr(settings, "media_max_upload_bytes", 5 * 1024 * 1024)
        if settings is not None
        else 5 * 1024 * 1024
    )
    return CatalogueService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        media_storage=LocalMediaStorageProvider(media_root or None),
        max_image_upload_bytes=max_bytes,
    )
