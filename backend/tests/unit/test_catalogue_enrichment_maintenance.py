import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from app.config import Settings
from app.core.uow import UnitOfWork
from app.modules.catalogue.enrichment.maintenance import (
    detect_missing_media_objects,
    purge_expired_enrichment_snapshots,
    purge_orphaned_media_objects,
    purge_orphaned_media_objects_with_report,
)
from app.modules.catalogue.models import CatalogueMediaAssetModel
from app.modules.catalogue.storage import (
    LocalMediaStorageProvider,
    MediaStorageError,
    S3MediaStorageProvider,
    generate_product_image_storage_key,
)
from app.worker import OutboxWorker
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.unit


class _FakeMaintenanceRepo:
    def __init__(
        self,
        purge_batches: list[int],
        existing_keys: set[str],
        *,
        media_assets: list[CatalogueMediaAssetModel] | None = None,
        raise_on_db_error: bool = False,
    ) -> None:
        self._batches = list(purge_batches)
        self._existing_keys = existing_keys
        self._media_assets = list(media_assets or [])
        self._raise_on_db_error = raise_on_db_error
        self.purge_calls: list[tuple[datetime, int]] = []

    async def purge_expired_raw_snapshots(self, *, cutoff: datetime, batch_size: int) -> int:
        self.purge_calls.append((cutoff, batch_size))
        if not self._batches:
            return 0
        return self._batches.pop(0)

    async def filter_existing_media_storage_keys(self, keys: Sequence[str]) -> set[str]:
        if self._raise_on_db_error:
            raise RuntimeError("Simulated DB unavailability")
        return {k for k in keys if k in self._existing_keys}

    async def list_media_assets_older_than(
        self, *, created_before: datetime, limit: int = 200
    ) -> list[CatalogueMediaAssetModel]:
        if self._raise_on_db_error:
            raise RuntimeError("Simulated DB unavailability")
        return [a for a in self._media_assets if a.created_at <= created_before][:limit]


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


@pytest.mark.asyncio
async def test_purge_orphans_handles_partial_delete_errors_and_is_idempotent(
    tmp_path: Path,
) -> None:
    class _FlakyDeleteStorage(LocalMediaStorageProvider):
        def __init__(self, root: Path, fail_key: str) -> None:
            super().__init__(root)
            self._fail_key = fail_key
            self._failed_once = False

        async def delete_object(self, storage_key: str) -> None:
            if storage_key == self._fail_key and not self._failed_once:
                self._failed_once = True
                raise MediaStorageError("Transient delete error")
            await super().delete_object(storage_key)

    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    orphan_fail = generate_product_image_storage_key(uuid4(), "jpg")
    orphan_ok = generate_product_image_storage_key(uuid4(), "png")
    storage = _FlakyDeleteStorage(tmp_path, orphan_fail)
    for key in (orphan_fail, orphan_ok):
        await storage.put_bytes(storage_key=key, data=b"old", content_type="image/png")
        p = tmp_path / Path(*key.split("/"))
        old_ts = (now - timedelta(hours=36)).timestamp()
        os.utime(p, (old_ts, old_ts))

    repo = _FakeMaintenanceRepo(purge_batches=[], existing_keys=set())

    first = await purge_orphaned_media_objects_with_report(
        uow_factory=lambda: _FakeUow(repo),
        repo_factory=lambda _uow: repo,
        storage=storage,
        grace_hours=24,
        clock=lambda: now,
    )
    assert first.orphans_scanned == 2
    assert first.orphans_deleted == 1
    assert first.orphan_delete_failures == 1
    assert await storage.object_exists(orphan_ok) is False
    assert await storage.object_exists(orphan_fail) is True

    # Retry / next run finishes remaining orphan idempotently
    second = await purge_orphaned_media_objects_with_report(
        uow_factory=lambda: _FakeUow(repo),
        repo_factory=lambda _uow: repo,
        storage=storage,
        grace_hours=24,
        clock=lambda: now,
    )
    assert second.orphans_deleted == 1
    assert second.orphan_delete_failures == 0
    assert await storage.object_exists(orphan_fail) is False

    third = await purge_orphaned_media_objects_with_report(
        uow_factory=lambda: _FakeUow(repo),
        repo_factory=lambda _uow: repo,
        storage=storage,
        grace_hours=24,
        clock=lambda: now,
    )
    assert third.orphans_scanned == 0
    assert third.orphans_deleted == 0


@pytest.mark.asyncio
async def test_detect_missing_media_objects_and_dependency_failure_safeguards(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    storage = LocalMediaStorageProvider(tmp_path)
    present_key = generate_product_image_storage_key(uuid4(), "png")
    missing_key = generate_product_image_storage_key(uuid4(), "jpg")
    young_missing_key = generate_product_image_storage_key(uuid4(), "webp")
    await storage.put_bytes(storage_key=present_key, data=b"ok", content_type="image/png")

    def _asset(
        asset_id: UUID, key: str, created_at: datetime, provider: str = "local"
    ) -> CatalogueMediaAssetModel:
        return CatalogueMediaAssetModel(
            id=asset_id,
            product_id=uuid4(),
            storage_provider=provider,
            storage_key=key,
            original_filename="test.png",
            content_type="image/png",
            size_bytes=2,
            sha256_checksum="a" * 64,
            public_url=f"/api/media/{key}",
            created_at=created_at,
        )

    missing_id = uuid4()
    repo = _FakeMaintenanceRepo(
        purge_batches=[],
        existing_keys={present_key, missing_key, young_missing_key},
        media_assets=[
            _asset(uuid4(), present_key, now - timedelta(hours=5)),
            _asset(missing_id, missing_key, now - timedelta(hours=5)),
            _asset(uuid4(), young_missing_key, now - timedelta(minutes=10)),
        ],
    )

    verified, missing_ids, aborted = await detect_missing_media_objects(
        uow_factory=lambda: _FakeUow(repo),
        repo_factory=lambda _uow: repo,
        storage=storage,
        grace_hours=1,
        clock=lambda: now,
    )
    assert aborted is False
    assert verified == 2
    assert missing_ids == (str(missing_id),)

    # Database failure aborts orphan cleanup safely without deleting anything
    broken_db_repo = _FakeMaintenanceRepo(
        purge_batches=[], existing_keys=set(), raise_on_db_error=True
    )
    old_ts = (now - timedelta(hours=36)).timestamp()
    os.utime(tmp_path / Path(*present_key.split("/")), (old_ts, old_ts))
    db_err_report = await purge_orphaned_media_objects_with_report(
        uow_factory=lambda: _FakeUow(broken_db_repo),
        repo_factory=lambda _uow: broken_db_repo,
        storage=storage,
        grace_hours=24,
        clock=lambda: now,
    )
    assert db_err_report.aborted_due_to_dependency_error is True
    assert db_err_report.orphans_deleted == 0
    assert await storage.object_exists(present_key) is True

    # Storage failure aborts missing-object detection without false missing alerts
    failing_s3 = S3MediaStorageProvider(
        bucket="grocery-prod-media",
        region="eu-west-1",
        access_key_id="AKIA_TEST",
        secret_access_key="secret-test-value",
        http_client=httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req: httpx.Response(503))
        ),
    )
    repo_s3 = _FakeMaintenanceRepo(
        purge_batches=[],
        existing_keys=set(),
        media_assets=[_asset(uuid4(), present_key, now - timedelta(hours=5), provider="s3")],
    )
    _v2, missing_s3, aborted_s3 = await detect_missing_media_objects(
        uow_factory=lambda: _FakeUow(repo_s3),
        repo_factory=lambda _uow: repo_s3,
        storage=failing_s3,
        grace_hours=1,
        clock=lambda: now,
    )
    assert aborted_s3 is True
    assert missing_s3 == ()
