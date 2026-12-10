"""FastAPI dependency wiring for CatalogueEnrichmentService and OpenFoodFactsProvider."""

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.auth.rate_limiter import PostgresSlidingWindowRateLimiter
from app.modules.catalogue.enrichment.media_ingestion import SafeExternalImageDownloader
from app.modules.catalogue.enrichment.provider import OpenFoodFactsProvider
from app.modules.catalogue.enrichment.service import CatalogueEnrichmentService
from app.modules.catalogue.storage_factory import (
    build_media_storage_provider,
    validate_storage_capabilities,
)


def _parse_csv_set(raw: str) -> frozenset[str]:
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def build_catalogue_enrichment_service(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
) -> CatalogueEnrichmentService:
    """Construct a CatalogueEnrichmentService with multi-instance rate limiting and media I/O."""
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    rate_limiter = PostgresSlidingWindowRateLimiter(
        uow_factory=uow_factory,
        max_requests=settings.openfoodfacts_rate_limit_requests,
        window_seconds=settings.openfoodfacts_rate_limit_window_seconds,
        error_message="External catalogue enrichment rate limit exceeded. Try again later.",
    )
    allowed_hosts = _parse_csv_set(settings.catalogue_enrichment_allowed_image_hosts)
    allowed_licenses = _parse_csv_set(settings.catalogue_enrichment_allowed_image_licenses)
    provider = OpenFoodFactsProvider(
        base_url=settings.openfoodfacts_base_url,
        user_agent=settings.openfoodfacts_user_agent,
        timeout_seconds=settings.openfoodfacts_timeout_seconds,
        max_retries=settings.openfoodfacts_max_retries,
        max_response_bytes=settings.openfoodfacts_max_response_bytes,
        allow_external_images=settings.catalogue_enrichment_allow_external_images,
        allowed_image_hosts=allowed_hosts,
        allowed_image_licenses=allowed_licenses,
        rate_limiter=rate_limiter,
    )
    media_storage = build_media_storage_provider(settings)
    if settings.catalogue_enrichment_allow_external_images:
        validate_storage_capabilities(settings=settings, storage=media_storage)
    image_downloader = SafeExternalImageDownloader(
        allowed_hosts=allowed_hosts,
        allowed_licenses=allowed_licenses,
        max_bytes=settings.media_max_upload_bytes,
        timeout_seconds=settings.openfoodfacts_timeout_seconds,
        user_agent=settings.openfoodfacts_user_agent,
    )
    return CatalogueEnrichmentService(
        uow_factory=uow_factory,
        provider=provider,
        media_storage=media_storage,
        image_downloader=image_downloader,
        allow_external_images=settings.catalogue_enrichment_allow_external_images,
        snapshot_retention_days=settings.catalogue_enrichment_snapshot_retention_days,
    )


def get_catalogue_enrichment_service(request: Request) -> CatalogueEnrichmentService:
    """FastAPI dependency returning a configured CatalogueEnrichmentService."""
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    return build_catalogue_enrichment_service(
        session_factory=session_factory,
        settings=settings,
    )
