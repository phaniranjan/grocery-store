"""Periodic maintenance helpers for enrichment snapshot retention and orphan media cleanup."""

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.core.uow import SqlAlchemyUnitOfWork, UnitOfWork
from app.modules.catalogue.enrichment.repository import SqlAlchemyCatalogueEnrichmentRepository
from app.modules.catalogue.storage import LocalMediaStorageProvider, MediaStorageProvider

logger = logging.getLogger(__name__)


class CatalogueMaintenanceRepository(Protocol):
    """Focused maintenance contract for snapshot retention and orphan media lookup."""

    async def purge_expired_raw_snapshots(self, *, cutoff: datetime, batch_size: int) -> int: ...

    async def filter_existing_media_storage_keys(self, keys: Sequence[str]) -> set[str]: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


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
    if grace_hours < 1:
        raise ValueError("grace_hours must be at least 1.")

    cutoff = clock() - timedelta(hours=grace_hours)
    candidate_keys = await storage.list_objects_older_than(cutoff=cutoff, limit=limit)
    if not candidate_keys:
        return 0

    async with uow_factory() as uow:
        repo = repo_factory(uow)
        existing_keys = await repo.filter_existing_media_storage_keys(candidate_keys)

    deleted = 0
    for key in candidate_keys:
        if key in existing_keys:
            continue
        try:
            await storage.delete_object(key)
            deleted += 1
        except OSError:
            logger.warning(
                "catalogue.media.orphan_delete_failed",
                extra={"storage_key": key},
            )
    return deleted


async def run_catalogue_enrichment_maintenance(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    storage: MediaStorageProvider | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> int:
    """Execute bounded raw-snapshot expiry purge and stale orphaned-media cleanup."""
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    resolved_storage = storage or LocalMediaStorageProvider(settings.media_local_root)
    purged_snapshots = await purge_expired_enrichment_snapshots(
        uow_factory=uow_factory,
        clock=clock,
    )
    deleted_orphans = await purge_orphaned_media_objects(
        uow_factory=uow_factory,
        storage=resolved_storage,
        grace_hours=settings.catalogue_media_orphan_grace_hours,
        clock=clock,
    )
    return purged_snapshots + deleted_orphans
