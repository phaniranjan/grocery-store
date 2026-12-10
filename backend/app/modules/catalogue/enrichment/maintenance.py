"""Periodic maintenance helpers for enrichment snapshot retention and media lifecycle recovery."""

import contextlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.uow import SqlAlchemyUnitOfWork, UnitOfWork
from app.modules.catalogue.enrichment.repository import SqlAlchemyCatalogueEnrichmentRepository
from app.modules.catalogue.models import (
    CatalogueMediaAssetModel,
    CatalogueMediaScanCheckpointModel,
)
from app.modules.catalogue.storage import MediaStorageError, MediaStorageProvider
from app.modules.catalogue.storage_factory import build_media_storage_provider

logger = logging.getLogger(__name__)

SCAN_NAME_ORPHAN_MEDIA = "orphan_media"
SCAN_NAME_MISSING_MEDIA = "missing_media"


@dataclass(frozen=True, slots=True)
class CatalogueMaintenanceOutcome:
    """Structured telemetry summary emitted by periodic enrichment and media maintenance."""

    purged_snapshots: int = 0
    orphans_scanned: int = 0
    orphans_deleted: int = 0
    orphan_delete_failures: int = 0
    assets_verified: int = 0
    missing_objects_detected: int = 0
    missing_asset_ids: tuple[str, ...] = ()
    skipped_locked: bool = False
    aborted_due_to_dependency_error: bool = False


class CatalogueMaintenanceRepository(Protocol):
    """Focused maintenance contract for snapshot retention and orphan/missing media lookup."""

    async def purge_expired_raw_snapshots(self, *, cutoff: datetime, batch_size: int) -> int: ...

    async def filter_existing_media_storage_keys(self, keys: Sequence[str]) -> set[str]: ...

    async def list_media_assets_older_than(
        self,
        *,
        created_before: datetime,
        limit: int = 200,
        after_created_at: datetime | None = None,
        after_id: UUID | None = None,
    ) -> list[CatalogueMediaAssetModel]: ...

    async def get_media_scan_checkpoint(
        self, scan_name: str, *, for_update: bool = False
    ) -> CatalogueMediaScanCheckpointModel | None: ...

    async def upsert_media_scan_checkpoint(
        self,
        *,
        scan_name: str,
        scope_key: str,
        cursor_after_key: str | None,
        cursor_created_at: datetime | None,
        cursor_asset_id: UUID | None,
        updated_at: datetime,
    ) -> None: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


def compute_storage_scope_key(storage: MediaStorageProvider) -> str:
    """Return a deterministic storage-scope identifier for checkpoint validity."""
    if storage.provider_name == "s3":
        bucket = getattr(storage, "bucket", "")
        key_prefix = getattr(storage, "key_prefix", "")
        return f"s3:{bucket}:{key_prefix}"[:512]
    if storage.provider_name == "local":
        root_dir = getattr(storage, "root_dir", "")
        return f"local:{root_dir}"[:512]
    return storage.provider_name[:512]


async def _save_scan_checkpoint(
    *,
    uow_factory: Callable[[], UnitOfWork],
    repo_factory: Callable[[UnitOfWork], CatalogueMaintenanceRepository],
    scan_name: str,
    scope_key: str,
    cursor_after_key: str | None = None,
    cursor_created_at: datetime | None = None,
    cursor_asset_id: UUID | None = None,
    updated_at: datetime,
) -> None:
    async with uow_factory() as uow:
        repo = repo_factory(uow)
        await repo.upsert_media_scan_checkpoint(
            scan_name=scan_name,
            scope_key=scope_key,
            cursor_after_key=cursor_after_key,
            cursor_created_at=cursor_created_at,
            cursor_asset_id=cursor_asset_id,
            updated_at=updated_at,
        )
        await uow.commit()


async def purge_expired_enrichment_snapshots(
    *,
    uow_factory: Callable[[], UnitOfWork],
    repo_factory: Callable[[UnitOfWork], CatalogueMaintenanceRepository] = lambda uow: (
        SqlAlchemyCatalogueEnrichmentRepository(uow.session)
    ),
    batch_size: int = 200,
    max_batches: int = 25,
    clock: Callable[[], datetime] = _utc_now,
) -> int:
    """Purge expired raw_snapshot payloads in bounded transactions while keeping audit summaries."""
    if max_batches < 1:
        raise ValueError("max_batches must be at least 1.")

    cutoff = clock()
    total_purged = 0
    for _ in range(max_batches):
        async with uow_factory() as uow:
            repo = repo_factory(uow)
            purged = await repo.purge_expired_raw_snapshots(cutoff=cutoff, batch_size=batch_size)
            await uow.commit()
        total_purged += purged
        if purged < batch_size:
            break
    return total_purged


async def purge_orphaned_media_objects_with_report(
    *,
    uow_factory: Callable[[], UnitOfWork],
    storage: MediaStorageProvider,
    repo_factory: Callable[[UnitOfWork], CatalogueMaintenanceRepository] = lambda uow: (
        SqlAlchemyCatalogueEnrichmentRepository(uow.session)
    ),
    grace_hours: int = 24,
    limit: int = 200,
    clock: Callable[[], datetime] = _utc_now,
) -> CatalogueMaintenanceOutcome:
    """Safely remove stale media objects lacking committed DB asset rows with full outcome stats."""
    if grace_hours < 1:
        raise ValueError("grace_hours must be at least 1.")

    cutoff = clock() - timedelta(hours=grace_hours)
    scope_key = compute_storage_scope_key(storage)
    start_after: str | None = None
    try:
        async with uow_factory() as uow:
            repo = repo_factory(uow)
            checkpoint = await repo.get_media_scan_checkpoint(SCAN_NAME_ORPHAN_MEDIA)
            if checkpoint is not None and checkpoint.scope_key == scope_key:
                start_after = checkpoint.cursor_after_key
    except Exception as exc:
        logger.warning(
            "catalogue.media.orphan_scan_aborted",
            extra={
                "provider": storage.provider_name,
                "reason": "database_unavailable",
                "error_type": type(exc).__name__,
            },
        )
        return CatalogueMaintenanceOutcome(aborted_due_to_dependency_error=True)

    try:
        scan_page = await storage.scan_objects_older_than(
            cutoff=cutoff,
            limit=limit,
            start_after=start_after,
        )
    except (MediaStorageError, OSError) as exc:
        logger.warning(
            "catalogue.media.orphan_scan_aborted",
            extra={
                "provider": storage.provider_name,
                "reason": "storage_unavailable",
                "error_type": type(exc).__name__,
            },
        )
        return CatalogueMaintenanceOutcome(aborted_due_to_dependency_error=True)

    candidate_keys = list(scan_page.keys)
    if not candidate_keys:
        if scan_page.next_cursor != start_after:
            try:
                await _save_scan_checkpoint(
                    uow_factory=uow_factory,
                    repo_factory=repo_factory,
                    scan_name=SCAN_NAME_ORPHAN_MEDIA,
                    scope_key=scope_key,
                    cursor_after_key=scan_page.next_cursor,
                    updated_at=clock(),
                )
            except Exception as exc:
                logger.warning(
                    "catalogue.media.orphan_checkpoint_save_failed",
                    extra={
                        "provider": storage.provider_name,
                        "error_type": type(exc).__name__,
                    },
                )
                return CatalogueMaintenanceOutcome(aborted_due_to_dependency_error=True)
        return CatalogueMaintenanceOutcome()

    try:
        async with uow_factory() as uow:
            repo = repo_factory(uow)
            existing_keys = await repo.filter_existing_media_storage_keys(candidate_keys)
    except Exception as exc:
        logger.warning(
            "catalogue.media.orphan_scan_aborted",
            extra={
                "provider": storage.provider_name,
                "reason": "database_unavailable",
                "error_type": type(exc).__name__,
            },
        )
        return CatalogueMaintenanceOutcome(
            orphans_scanned=len(candidate_keys),
            aborted_due_to_dependency_error=True,
        )

    deleted = 0
    delete_failures = 0
    last_safe_contiguous_key: str | None = start_after
    encountered_failure = False
    for key in candidate_keys:
        if key in existing_keys:
            if not encountered_failure:
                last_safe_contiguous_key = key
            continue
        try:
            await storage.delete_object(key)
            deleted += 1
            if not encountered_failure:
                last_safe_contiguous_key = key
        except (MediaStorageError, OSError) as exc:
            delete_failures += 1
            encountered_failure = True
            logger.warning(
                "catalogue.media.orphan_delete_failed",
                extra={
                    "provider": storage.provider_name,
                    "storage_key": key,
                    "error_type": type(exc).__name__,
                },
            )

    next_cursor = last_safe_contiguous_key if delete_failures > 0 else scan_page.next_cursor
    checkpoint_failed = False
    try:
        await _save_scan_checkpoint(
            uow_factory=uow_factory,
            repo_factory=repo_factory,
            scan_name=SCAN_NAME_ORPHAN_MEDIA,
            scope_key=scope_key,
            cursor_after_key=next_cursor,
            updated_at=clock(),
        )
    except Exception as exc:
        checkpoint_failed = True
        logger.warning(
            "catalogue.media.orphan_checkpoint_save_failed",
            extra={
                "provider": storage.provider_name,
                "error_type": type(exc).__name__,
            },
        )

    return CatalogueMaintenanceOutcome(
        orphans_scanned=len(candidate_keys),
        orphans_deleted=deleted,
        orphan_delete_failures=delete_failures,
        aborted_due_to_dependency_error=checkpoint_failed,
    )


async def purge_orphaned_media_objects(
    *,
    uow_factory: Callable[[], UnitOfWork],
    storage: MediaStorageProvider,
    repo_factory: Callable[[UnitOfWork], CatalogueMaintenanceRepository] = lambda uow: (
        SqlAlchemyCatalogueEnrichmentRepository(uow.session)
    ),
    grace_hours: int = 24,
    limit: int = 200,
    clock: Callable[[], datetime] = _utc_now,
) -> int:
    """Remove stale media objects older than grace_hours that lack a DB asset row."""
    outcome = await purge_orphaned_media_objects_with_report(
        uow_factory=uow_factory,
        storage=storage,
        repo_factory=repo_factory,
        grace_hours=grace_hours,
        limit=limit,
        clock=clock,
    )
    return outcome.orphans_deleted


async def detect_missing_media_objects(
    *,
    uow_factory: Callable[[], UnitOfWork],
    storage: MediaStorageProvider,
    repo_factory: Callable[[UnitOfWork], CatalogueMaintenanceRepository] = lambda uow: (
        SqlAlchemyCatalogueEnrichmentRepository(uow.session)
    ),
    grace_hours: int = 1,
    limit: int = 200,
    clock: Callable[[], datetime] = _utc_now,
) -> tuple[int, tuple[str, ...], bool]:
    """Verify committed DB media records exist in the active storage backend without auto-wiping."""
    if grace_hours < 1:
        raise ValueError("grace_hours must be at least 1.")

    cutoff = clock() - timedelta(hours=grace_hours)
    scope_key = compute_storage_scope_key(storage)
    after_created_at: datetime | None = None
    after_id: UUID | None = None
    try:
        async with uow_factory() as uow:
            repo = repo_factory(uow)
            checkpoint = await repo.get_media_scan_checkpoint(SCAN_NAME_MISSING_MEDIA)
            if checkpoint is not None and checkpoint.scope_key == scope_key:
                after_created_at = checkpoint.cursor_created_at
                after_id = checkpoint.cursor_asset_id
            assets = await repo.list_media_assets_older_than(
                created_before=cutoff,
                limit=limit,
                after_created_at=after_created_at,
                after_id=after_id,
            )
            # Extract scalars inside UoW before closing session to avoid DetachedInstanceError.
            asset_refs = [
                (
                    str(asset.id),
                    str(asset.product_id) if asset.product_id else None,
                    asset.storage_provider,
                    asset.storage_key,
                    asset.created_at,
                    asset.id,
                )
                for asset in assets
            ]
    except Exception as exc:
        logger.warning(
            "catalogue.media.missing_check_aborted",
            extra={
                "provider": storage.provider_name,
                "reason": "database_unavailable",
                "error_type": type(exc).__name__,
            },
        )
        return 0, (), True

    if not asset_refs:
        if after_created_at is not None or after_id is not None:
            try:
                await _save_scan_checkpoint(
                    uow_factory=uow_factory,
                    repo_factory=repo_factory,
                    scan_name=SCAN_NAME_MISSING_MEDIA,
                    scope_key=scope_key,
                    cursor_created_at=None,
                    cursor_asset_id=None,
                    updated_at=clock(),
                )
            except Exception as exc:
                logger.warning(
                    "catalogue.media.missing_checkpoint_save_failed",
                    extra={
                        "provider": storage.provider_name,
                        "error_type": type(exc).__name__,
                    },
                )
                return 0, (), True
        return 0, (), False

    verified = 0
    missing_ids: list[str] = []
    for asset_id, product_id, storage_provider, storage_key, _created_at, _uuid in asset_refs:
        if storage_provider != storage.provider_name:
            continue
        verified += 1
        try:
            exists = await storage.object_exists(storage_key)
        except (MediaStorageError, OSError) as exc:
            logger.warning(
                "catalogue.media.missing_check_aborted",
                extra={
                    "provider": storage.provider_name,
                    "reason": "storage_unavailable",
                    "error_type": type(exc).__name__,
                },
            )
            return verified, tuple(missing_ids), True
        if not exists:
            missing_ids.append(asset_id)
            logger.warning(
                "catalogue.media.missing_object_detected",
                extra={
                    "media_asset_id": asset_id,
                    "product_id": product_id,
                    "storage_provider": storage_provider,
                    "storage_key": storage_key,
                },
            )

    has_more = limit >= 1 and len(asset_refs) >= limit
    next_created_at = asset_refs[-1][4] if has_more else None
    next_asset_id = asset_refs[-1][5] if has_more else None
    try:
        await _save_scan_checkpoint(
            uow_factory=uow_factory,
            repo_factory=repo_factory,
            scan_name=SCAN_NAME_MISSING_MEDIA,
            scope_key=scope_key,
            cursor_created_at=next_created_at,
            cursor_asset_id=next_asset_id,
            updated_at=clock(),
        )
    except Exception as exc:
        logger.warning(
            "catalogue.media.missing_checkpoint_save_failed",
            extra={
                "provider": storage.provider_name,
                "error_type": type(exc).__name__,
            },
        )
        return verified, tuple(missing_ids), True

    return verified, tuple(missing_ids), False


async def _execute_maintenance_steps(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    storage: MediaStorageProvider,
    clock: Callable[[], datetime],
) -> CatalogueMaintenanceOutcome:
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    purged_snapshots = 0
    snapshot_error = False
    try:
        purged_snapshots = await purge_expired_enrichment_snapshots(
            uow_factory=uow_factory,
            clock=clock,
        )
    except Exception as exc:
        snapshot_error = True
        logger.warning(
            "catalogue.enrichment.snapshot_purge_aborted",
            extra={"error_type": type(exc).__name__},
        )

    orphan_outcome = await purge_orphaned_media_objects_with_report(
        uow_factory=uow_factory,
        storage=storage,
        grace_hours=settings.catalogue_media_orphan_grace_hours,
        limit=settings.media_orphan_scan_batch_size,
        clock=clock,
    )
    verified, missing_ids, missing_aborted = await detect_missing_media_objects(
        uow_factory=uow_factory,
        storage=storage,
        grace_hours=settings.media_missing_object_grace_hours,
        limit=settings.media_missing_scan_batch_size,
        clock=clock,
    )
    outcome = CatalogueMaintenanceOutcome(
        purged_snapshots=purged_snapshots,
        orphans_scanned=orphan_outcome.orphans_scanned,
        orphans_deleted=orphan_outcome.orphans_deleted,
        orphan_delete_failures=orphan_outcome.orphan_delete_failures,
        assets_verified=verified,
        missing_objects_detected=len(missing_ids),
        missing_asset_ids=missing_ids,
        skipped_locked=False,
        aborted_due_to_dependency_error=(
            snapshot_error or orphan_outcome.aborted_due_to_dependency_error or missing_aborted
        ),
    )
    logger.info(
        "catalogue.media.maintenance_outcome",
        extra={
            "provider": storage.provider_name,
            "purged_snapshots": outcome.purged_snapshots,
            "orphans_scanned": outcome.orphans_scanned,
            "orphans_deleted": outcome.orphans_deleted,
            "orphan_delete_failures": outcome.orphan_delete_failures,
            "assets_verified": outcome.assets_verified,
            "missing_objects_detected": outcome.missing_objects_detected,
            "aborted_due_to_dependency_error": outcome.aborted_due_to_dependency_error,
        },
    )
    return outcome


async def run_catalogue_enrichment_maintenance_with_report(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    storage: MediaStorageProvider | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> CatalogueMaintenanceOutcome:
    """Coordinate enrichment & media lifecycle recovery under a PostgreSQL session advisory lock."""
    resolved_storage = storage or build_media_storage_provider(settings)
    engine = session_factory.kw.get("bind")
    if engine is None or getattr(engine.dialect, "name", "") != "postgresql":
        return await _execute_maintenance_steps(
            session_factory=session_factory,
            settings=settings,
            storage=resolved_storage,
            clock=clock,
        )

    lock_id = settings.media_cleanup_advisory_lock_id
    lock_acquired = False
    async with engine.connect() as raw_conn:
        autocommit_conn = await raw_conn.execution_options(isolation_level="AUTOCOMMIT")
        try:
            lock_acquired = bool(
                await autocommit_conn.scalar(
                    text("SELECT pg_try_advisory_lock(:lock_id)"),
                    {"lock_id": lock_id},
                )
            )
            if not lock_acquired:
                logger.info(
                    "catalogue.media.maintenance_skipped_locked",
                    extra={"lock_id": lock_id},
                )
                return CatalogueMaintenanceOutcome(skipped_locked=True)
            return await _execute_maintenance_steps(
                session_factory=session_factory,
                settings=settings,
                storage=resolved_storage,
                clock=clock,
            )
        finally:
            if lock_acquired:
                with contextlib.suppress(Exception):
                    await autocommit_conn.execute(
                        text("SELECT pg_advisory_unlock(:lock_id)"),
                        {"lock_id": lock_id},
                    )


async def run_catalogue_enrichment_maintenance(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    storage: MediaStorageProvider | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> int:
    """Run bounded snapshot expiry, orphan cleanup, and missing-object checks."""
    outcome = await run_catalogue_enrichment_maintenance_with_report(
        session_factory=session_factory,
        settings=settings,
        storage=storage,
        clock=clock,
    )
    return outcome.purged_snapshots + outcome.orphans_deleted
