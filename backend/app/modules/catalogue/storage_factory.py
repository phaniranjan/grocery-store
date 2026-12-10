"""Centralized factory and capability validation for product media storage providers."""

from app.config import Settings
from app.modules.catalogue.storage import (
    LocalMediaStorageProvider,
    MediaStorageProvider,
    S3MediaStorageProvider,
)


def build_media_storage_provider(settings: Settings) -> MediaStorageProvider:
    """Instantiate the configured MediaStorageProvider from runtime Settings."""
    if settings.media_storage_backend == "s3":
        return S3MediaStorageProvider(
            bucket=settings.media_s3_bucket,
            region=settings.media_s3_region,
            access_key_id=settings.media_s3_access_key_id,
            secret_access_key=settings.media_s3_secret_access_key,
            endpoint_url=settings.media_s3_endpoint_url,
            key_prefix=settings.media_s3_key_prefix,
            public_base_url=settings.media_s3_public_base_url,
            force_path_style=settings.media_s3_force_path_style,
            timeout_seconds=settings.media_s3_timeout_seconds,
            supports_lifecycle_cleanup=settings.media_s3_lifecycle_cleanup_supported,
        )
    return LocalMediaStorageProvider(settings.media_local_root or None)


def validate_storage_capabilities(
    *,
    settings: Settings,
    storage: MediaStorageProvider,
    require_persistence: bool = False,
) -> None:
    """Verify the configured media storage provider supports required persistence & cleanup."""
    if (require_persistence or settings.app_env in {"staging", "production"}) and not getattr(
        storage, "is_persistent", False
    ):
        raise ValueError(
            "Persistent media storage is required; ephemeral local storage cannot be used in "
            "staging or production."
        )

    has_listing = callable(getattr(storage, "list_objects_older_than", None))
    has_exists = callable(getattr(storage, "object_exists", None))
    supports_cleanup = bool(getattr(storage, "supports_lifecycle_cleanup", False))
    if not (has_listing and has_exists and supports_cleanup):
        raise ValueError(
            "Configured media storage provider lacks required lifecycle cleanup or "
            "object-existence capabilities."
        )
