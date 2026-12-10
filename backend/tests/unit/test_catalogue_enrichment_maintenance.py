import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.uow import UnitOfWork
from app.modules.catalogue.enrichment.maintenance import (
    purge_expired_enrichment_snapshots,
    purge_orphaned_media_objects,
)
from app.modules.catalogue.storage import (
    LocalMediaStorageProvider,
    generate_product_image_storage_key,
)
from app.worker import OutboxWorker
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.unit


class _FakeMaintenanceRepo:
    def __init__(self, purge_batches: list[int], existing_keys: set[str]) -> None:
        self._batches = list(purge_batches)
        self._existing_keys = existing_keys
        self.purge_calls: list[tuple[datetime, int]] = []

    async def purge_expired_raw_snapshots(self, *, cutoff: datetime, batch_size: int) -> int:
        self.purge_calls.append((cutoff, batch_size))
        if not self._batches:
            return 0
        return self._batches.pop(0)

    async def filter_existing_media_storage_keys(self, keys: Sequence[str]) -> set[str]:
        return {k for k in keys if k in self._existing_keys}


class _FakeUow:
    def __init__(self, repo: _FakeMaintenanceRepo) -> None:
        self._repo = repo
        self.committed = False
        self.session: AsyncSession = cast(AsyncSession, None)

    async def __aenter__(self) -> "_FakeUow":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        return None


@pytest.mark.asyncio
async def test_purge_expired_enrichment_snapshots_batches_until_drained() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    repo = _FakeMaintenanceRepo(purge_batches=[2, 2, 1], existing_keys=set())
    uows: list[_FakeUow] = []

    def uow_factory() -> UnitOfWork:
        uow = _FakeUow(repo)
        uows.append(uow)
        return uow

    purged = await purge_expired_enrichment_snapshots(
        uow_factory=uow_factory,
        repo_factory=lambda _uow: repo,
        batch_size=2,
        max_batches=10,
        clock=lambda: now,
    )
    assert purged == 5
    assert len(repo.purge_calls) == 3
    assert all(u.committed for u in uows)


@pytest.mark.asyncio
async def test_purge_orphaned_media_objects_respects_grace_period_and_db_records(
    tmp_path: Path,
) -> None:
    storage = LocalMediaStorageProvider(tmp_path)
    product_id = uuid4()
    active_key = generate_product_image_storage_key(product_id, "jpg")
    stale_orphan_key = generate_product_image_storage_key(product_id, "png")
    fresh_orphan_key = generate_product_image_storage_key(product_id, "webp")

    await storage.put_bytes(storage_key=active_key, data=b"active", content_type="image/jpeg")
    await storage.put_bytes(
        storage_key=stale_orphan_key, data=b"stale-orphan", content_type="image/png"
    )
    await storage.put_bytes(
        storage_key=fresh_orphan_key, data=b"fresh-orphan", content_type="image/webp"
    )

    old_mtime = (datetime.now(UTC) - timedelta(hours=48)).timestamp()
    for key in (active_key, stale_orphan_key):
        path = tmp_path / Path(*key.split("/"))
        path.touch()
        os.utime(path, (old_mtime, old_mtime))

    repo = _FakeMaintenanceRepo(purge_batches=[], existing_keys={active_key})
    deleted = await purge_orphaned_media_objects(
        uow_factory=lambda: _FakeUow(repo),
        repo_factory=lambda _uow: repo,
        storage=storage,
        grace_hours=24,
        clock=lambda: datetime.now(UTC),
    )

    assert deleted == 1
    active_obj = await storage.get_bytes(active_key)
    fresh_obj = await storage.get_bytes(fresh_orphan_key)
    assert active_obj is not None and active_obj.content == b"active"
    assert fresh_obj is not None and fresh_obj.content == b"fresh-orphan"
    assert await storage.get_bytes(stale_orphan_key) is None


@pytest.mark.asyncio
async def test_outbox_worker_runs_enrichment_cleanup_hook_during_maintenance() -> None:
    processor = AsyncMock()
    enrichment_cleanup = AsyncMock(return_value=3)
    worker = OutboxWorker(
        processor=processor,
        settings=Settings(),
        enrichment_cleanup_fn=enrichment_cleanup,
    )
    await worker.run_once(run_maintenance=True)
    enrichment_cleanup.assert_awaited_once()


def test_settings_defaults_for_catalogue_enrichment_safeguards() -> None:
    settings = Settings()
    assert settings.catalogue_enrichment_allow_external_images is False
    assert settings.catalogue_enrichment_snapshot_retention_days >= 1
    assert settings.openfoodfacts_rate_limit_requests >= 1
