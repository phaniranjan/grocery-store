import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from app.config import Settings
from app.core.database import create_db_engine, create_session_factory
from app.modules.catalogue.enrichment.maintenance import (
    run_catalogue_enrichment_maintenance_with_report,
)
from app.modules.catalogue.storage import (
    S3MediaStorageProvider,
    generate_product_image_storage_key,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run_alembic(*args: str) -> None:
    alembic_exe = Path(sys.executable).with_name("alembic")
    cmd = (
        [str(alembic_exe), *args]
        if alembic_exe.exists()
        else [sys.executable, "-m", "alembic", *args]
    )
    subprocess.run(cmd, cwd=BACKEND_ROOT, check=True, capture_output=True, text=True)


@pytest.fixture
async def migrated_db() -> AsyncIterator[Settings]:
    """Reset PostgreSQL schema and upgrade to head cleanly before each integration test."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


class _ConcurrentFakeS3Transport(httpx.AsyncBaseTransport):
    def __init__(self, *, now: datetime) -> None:
        self._now = now
        self.objects: dict[str, tuple[bytes, str, datetime]] = {}
        self.list_calls = 0
        self.list_entered = asyncio.Event()
        self.list_release = asyncio.Event()
        self.block_on_first_list = False
        self.forced_list_error_status: int | None = None
        self.forced_head_error_status: int | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        parsed = urlsplit(str(request.url))
        parts = parsed.path.lstrip("/").split("/", 1)
        obj_key = parts[1] if len(parts) > 1 else ""

        if request.method == "GET" and "list-type=2" in parsed.query:
            self.list_calls += 1
            if self.block_on_first_list and self.list_calls == 1:
                self.list_entered.set()
                await self.list_release.wait()
            if self.forced_list_error_status is not None:
                return httpx.Response(self.forced_list_error_status)
            qs = parse_qs(parsed.query)
            prefix = qs.get("prefix", [""])[0]
            start_after = qs.get("start-after", [None])[0]
            continuation = qs.get("continuation-token", [None])[0]
            max_keys = int(qs.get("max-keys", ["1000"])[0])
            matching = sorted(
                k
                for k in self.objects
                if k.startswith(prefix) and (start_after is None or k > start_after)
            )
            offset = int(continuation) if continuation is not None else 0
            page = matching[offset : offset + max_keys]
            next_offset = offset + max_keys
            is_truncated = next_offset < len(matching)
            contents_xml = "".join(
                f"<Contents><Key>{k}</Key>"
                f"<LastModified>{self.objects[k][2].strftime('%Y-%m-%dT%H:%M:%S.000Z')}</LastModified>"
                f"<Size>{len(self.objects[k][0])}</Size></Contents>"
                for k in page
            )
            token_xml = (
                f"<NextContinuationToken>{next_offset}</NextContinuationToken>"
                if is_truncated
                else ""
            )
            xml_body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<IsTruncated>{'true' if is_truncated else 'false'}</IsTruncated>"
                f"{token_xml}{contents_xml}</ListBucketResult>"
            )
            return httpx.Response(200, content=xml_body.encode("utf-8"))

        if request.method == "HEAD":
            if self.forced_head_error_status is not None:
                return httpx.Response(self.forced_head_error_status)
            item = self.objects.get(obj_key)
            return httpx.Response(200 if item is not None else 404)

        if request.method == "DELETE":
            self.objects.pop(obj_key, None)
            return httpx.Response(204)

        return httpx.Response(404)


async def _seed_product_and_media_asset(
    conn: AsyncConnection,
    *,
    now: datetime,
    storage_key: str,
    storage_provider: str = "s3",
) -> UUID:
    tax_id = uuid4()
    cat_id = uuid4()
    prod_id = uuid4()
    asset_id = uuid4()
    await conn.execute(
        text(
            "INSERT INTO tax_categories (id, code, name, rate, is_active) "
            "VALUES (:id, :code, 'Zero', :rate, true)"
        ),
        {"id": tax_id, "code": f"ZERO_{tax_id.hex[:6]}", "rate": Decimal("0.0000")},
    )
    await conn.execute(
        text(
            "INSERT INTO categories (id, name, slug, sort_order, is_active) "
            "VALUES (:id, 'Dairy', :slug, 1, true)"
        ),
        {"id": cat_id, "slug": f"dairy-{cat_id.hex[:6]}"},
    )
    await conn.execute(
        text(
            "INSERT INTO products ("
            "id, category_id, tax_category_id, sku, barcode, name, slug, "
            "pricing_unit, unit_display_label, unit_price_incl_vat, deposit_amount_eur, "
            "allergens, dietary_tags, is_age_restricted, is_active"
            ") VALUES ("
            ":id, :cat_id, :tax_id, :sku, :barcode, 'Irish Milk', :slug, "
            "'UNIT', '1L', :price, 0.00, '{}'::text[], '{}'::text[], false, true)"
        ),
        {
            "id": prod_id,
            "cat_id": cat_id,
            "tax_id": tax_id,
            "sku": f"MILK-{prod_id.hex[:6]}",
            "barcode": "5391516590013",
            "slug": f"milk-{prod_id.hex[:6]}",
            "price": Decimal("1.50"),
        },
    )
    await conn.execute(
        text(
            "INSERT INTO catalogue_media_assets ("
            "id, product_id, storage_provider, storage_key, content_type, "
            "size_bytes, sha256_checksum, public_url, created_at"
            ") VALUES ("
            ":id, :pid, :prov, :key, 'image/png', 128, :sha, :url, :created_at)"
        ),
        {
            "id": asset_id,
            "pid": prod_id,
            "prov": storage_provider,
            "key": storage_key,
            "sha": "b" * 64,
            "url": f"/api/media/{storage_key}",
            "created_at": now - timedelta(hours=48),
        },
    )
    return asset_id


@pytest.mark.integration
async def test_postgres_media_lifecycle_reaps_orphans_detects_missing_and_serializes_workers(
    migrated_db: Settings,
) -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    transport = _ConcurrentFakeS3Transport(now=now)
    storage = S3MediaStorageProvider(
        bucket="grocery-prod-media",
        region="eu-west-1",
        access_key_id="AKIA_TEST",
        secret_access_key="secret-test-value",
        endpoint_url="https://s3.eu-west-1.internal:9000",
        key_prefix="prod",
        force_path_style=True,
        http_client=httpx.AsyncClient(transport=transport),
        now_fn=lambda: now,
    )

    referenced_key = generate_product_image_storage_key(uuid4(), "png")
    missing_db_key = generate_product_image_storage_key(uuid4(), "jpg")
    stale_orphan_key = generate_product_image_storage_key(uuid4(), "png")
    fresh_orphan_key = generate_product_image_storage_key(uuid4(), "webp")

    transport.objects[f"prod/{referenced_key}"] = (b"ref", "image/png", now - timedelta(hours=48))
    transport.objects[f"prod/{stale_orphan_key}"] = (
        b"orph",
        "image/png",
        now - timedelta(hours=48),
    )
    transport.objects[f"prod/{fresh_orphan_key}"] = (b"new", "image/webp", now - timedelta(hours=2))

    try:
        async with engine.begin() as conn:
            await _seed_product_and_media_asset(conn, now=now, storage_key=referenced_key)
            missing_asset_id = await _seed_product_and_media_asset(
                conn, now=now, storage_key=missing_db_key
            )

        # Concurrent run 1 acquires advisory lock and pauses during S3 list
        transport.block_on_first_list = True
        first_task = asyncio.create_task(
            run_catalogue_enrichment_maintenance_with_report(
                session_factory=session_factory,
                settings=migrated_db,
                storage=storage,
                clock=lambda: now,
            )
        )
        await transport.list_entered.wait()

        # Concurrent run 2 skips immediately due to PostgreSQL advisory lock
        second_report = await run_catalogue_enrichment_maintenance_with_report(
            session_factory=session_factory,
            settings=migrated_db,
            storage=storage,
            clock=lambda: now,
        )
        assert second_report.skipped_locked is True
        assert transport.list_calls == 1

        transport.list_release.set()
        first_report = await first_task
        assert first_report.skipped_locked is False
        assert first_report.aborted_due_to_dependency_error is False
        assert first_report.orphans_scanned == 2
        assert first_report.orphans_deleted == 1
        assert first_report.missing_objects_detected == 1
        assert first_report.missing_asset_ids == (str(missing_asset_id),)

        assert f"prod/{stale_orphan_key}" not in transport.objects
        assert f"prod/{referenced_key}" in transport.objects
        assert f"prod/{fresh_orphan_key}" in transport.objects

        # Re-running after lock release is idempotent (0 new orphan deletions)
        transport.block_on_first_list = False
        repeat_report = await run_catalogue_enrichment_maintenance_with_report(
            session_factory=session_factory,
            settings=migrated_db,
            storage=storage,
            clock=lambda: now,
        )
        assert repeat_report.skipped_locked is False
        assert repeat_report.orphans_deleted == 0
        assert repeat_report.missing_objects_detected == 1
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_resumable_media_cleanup_checkpoints_avoid_starvation_and_preserve_safety(
    migrated_db: Settings,
) -> None:
    """Verify PostgreSQL checkpoints prevent bounded scan starvation past 200 items."""
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    transport = _ConcurrentFakeS3Transport(now=now)

    def _build_storage() -> S3MediaStorageProvider:
        return S3MediaStorageProvider(
            bucket="grocery-prod-media",
            region="eu-west-1",
            access_key_id="AKIA_TEST",
            secret_access_key="secret-test-value",
            endpoint_url="https://s3.eu-west-1.internal:9000",
            key_prefix="prod",
            force_path_style=True,
            http_client=httpx.AsyncClient(transport=transport),
            now_fn=lambda: now,
        )

    referenced_keys = [
        f"products/00000000-0000-4000-8000-000000000001/{i:032x}.png" for i in range(205)
    ]
    orphan_a = f"products/ffffffff-ffff-4000-8000-ffffffffffff/{1:032x}.png"
    orphan_b = f"products/ffffffff-ffff-4000-8000-ffffffffffff/{2:032x}.png"
    late_missing_key = f"products/eeeeeeee-eeee-4000-8000-eeeeeeeeeeee/{99:032x}.jpg"
    late_missing_id = uuid4()

    for key in referenced_keys:
        transport.objects[f"prod/{key}"] = (b"ref", "image/png", now - timedelta(hours=48))
    transport.objects[f"prod/{orphan_a}"] = (b"orph-a", "image/png", now - timedelta(hours=48))
    transport.objects[f"prod/{orphan_b}"] = (b"orph-b", "image/png", now - timedelta(hours=48))

    engine_setup = create_db_engine(migrated_db)
    try:
        async with engine_setup.begin() as conn:
            tax_id = uuid4()
            cat_id = uuid4()
            prod_id = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) "
                    "VALUES (:id, :code, 'Zero', :rate, true)"
                ),
                {"id": tax_id, "code": f"ZERO_{tax_id.hex[:6]}", "rate": Decimal("0.0000")},
            )
            await conn.execute(
                text(
                    "INSERT INTO categories (id, name, slug, sort_order, is_active) "
                    "VALUES (:id, 'Dairy', :slug, 1, true)"
                ),
                {"id": cat_id, "slug": f"dairy-{cat_id.hex[:6]}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO products ("
                    "id, category_id, tax_category_id, sku, barcode, name, slug, "
                    "pricing_unit, unit_display_label, unit_price_incl_vat, deposit_amount_eur, "
                    "allergens, dietary_tags, is_age_restricted, is_active"
                    ") VALUES ("
                    ":id, :cat_id, :tax_id, :sku, :barcode, 'Irish Milk', :slug, "
                    "'UNIT', '1L', :price, 0.00, '{}'::text[], '{}'::text[], false, true)"
                ),
                {
                    "id": prod_id,
                    "cat_id": cat_id,
                    "tax_id": tax_id,
                    "sku": f"MILK-{prod_id.hex[:6]}",
                    "barcode": "5391516590020",
                    "slug": f"milk-{prod_id.hex[:6]}",
                    "price": Decimal("1.50"),
                },
            )
            rows = [
                {
                    "id": uuid4(),
                    "pid": prod_id,
                    "prov": "s3",
                    "key": key,
                    "sha": "a" * 64,
                    "url": f"/api/media/{key}",
                    "created_at": now - timedelta(hours=50) + timedelta(seconds=idx),
                }
                for idx, key in enumerate(referenced_keys)
            ]
            rows.append(
                {
                    "id": late_missing_id,
                    "pid": prod_id,
                    "prov": "s3",
                    "key": late_missing_key,
                    "sha": "b" * 64,
                    "url": f"/api/media/{late_missing_key}",
                    "created_at": now - timedelta(hours=5),
                }
            )
            await conn.execute(
                text(
                    "INSERT INTO catalogue_media_assets ("
                    "id, product_id, storage_provider, storage_key, content_type, "
                    "size_bytes, sha256_checksum, public_url, created_at"
                    ") VALUES ("
                    ":id, :pid, :prov, :key, 'image/png', 128, :sha, :url, :created_at)"
                ),
                rows,
            )
    finally:
        await engine_setup.dispose()

    # Worker 1 Pass 1: scans first 200 referenced items (no deletions or missing items yet),
    # saving persistent checkpoints in PostgreSQL.
    engine1 = create_db_engine(migrated_db)
    try:
        sf1 = create_session_factory(engine1)
        pass1 = await run_catalogue_enrichment_maintenance_with_report(
            session_factory=sf1,
            settings=migrated_db,
            storage=_build_storage(),
            clock=lambda: now,
        )
        assert pass1.aborted_due_to_dependency_error is False
        assert pass1.orphans_scanned == 200
        assert pass1.orphans_deleted == 0
        assert pass1.assets_verified == 200
        assert pass1.missing_objects_detected == 0

        async with engine1.connect() as conn:
            orphan_cp_before = await conn.scalar(
                text(
                    "SELECT cursor_after_key FROM catalogue_media_scan_checkpoints "
                    "WHERE scan_name = 'orphan_media'"
                )
            )
            missing_cp_before = await conn.scalar(
                text(
                    "SELECT cursor_asset_id FROM catalogue_media_scan_checkpoints "
                    "WHERE scan_name = 'missing_media'"
                )
            )
        assert orphan_cp_before == referenced_keys[199]
        assert missing_cp_before is not None
    finally:
        await engine1.dispose()

    # Simulate worker restart + transient S3 outage: checkpoint MUST freeze untouched!
    transport.forced_list_error_status = 503
    transport.forced_head_error_status = 503
    engine_fail = create_db_engine(migrated_db)
    try:
        sf_fail = create_session_factory(engine_fail)
        failed = await run_catalogue_enrichment_maintenance_with_report(
            session_factory=sf_fail,
            settings=migrated_db,
            storage=_build_storage(),
            clock=lambda: now,
        )
        assert failed.aborted_due_to_dependency_error is True
        assert failed.orphans_deleted == 0
        assert f"prod/{orphan_a}" in transport.objects
        assert f"prod/{orphan_b}" in transport.objects

        async with engine_fail.connect() as conn:
            assert (
                await conn.scalar(
                    text(
                        "SELECT cursor_after_key FROM catalogue_media_scan_checkpoints "
                        "WHERE scan_name = 'orphan_media'"
                    )
                )
                == orphan_cp_before
            )
            assert (
                await conn.scalar(
                    text(
                        "SELECT cursor_asset_id FROM catalogue_media_scan_checkpoints "
                        "WHERE scan_name = 'missing_media'"
                    )
                )
                == missing_cp_before
            )
    finally:
        await engine_fail.dispose()

    # Worker 2 (fresh engine after restart, recovered storage): resumes from PostgreSQL checkpoint
    # while concurrent Worker 3 is cleanly blocked by the advisory lock.
    transport.forced_list_error_status = None
    transport.forced_head_error_status = None
    transport.list_calls = 0
    transport.block_on_first_list = True
    engine2 = create_db_engine(migrated_db)
    try:
        sf2 = create_session_factory(engine2)
        resumed_task = asyncio.create_task(
            run_catalogue_enrichment_maintenance_with_report(
                session_factory=sf2,
                settings=migrated_db,
                storage=_build_storage(),
                clock=lambda: now,
            )
        )
        await transport.list_entered.wait()

        concurrent_skip = await run_catalogue_enrichment_maintenance_with_report(
            session_factory=sf2,
            settings=migrated_db,
            storage=_build_storage(),
            clock=lambda: now,
        )
        assert concurrent_skip.skipped_locked is True

        transport.list_release.set()
        pass2 = await resumed_task
        assert pass2.aborted_due_to_dependency_error is False
        assert pass2.orphans_deleted == 2
        assert f"prod/{orphan_a}" not in transport.objects
        assert f"prod/{orphan_b}" not in transport.objects
        assert all(f"prod/{k}" in transport.objects for k in referenced_keys)
        assert pass2.assets_verified == 6
        assert pass2.missing_objects_detected == 1
        assert pass2.missing_asset_ids == (str(late_missing_id),)

        async with engine2.connect() as conn:
            assert (
                await conn.scalar(
                    text(
                        "SELECT cursor_after_key FROM catalogue_media_scan_checkpoints "
                        "WHERE scan_name = 'orphan_media'"
                    )
                )
                is None
            )
            assert (
                await conn.scalar(
                    text(
                        "SELECT cursor_asset_id FROM catalogue_media_scan_checkpoints "
                        "WHERE scan_name = 'missing_media'"
                    )
                )
                is None
            )

        # Idempotent subsequent run starts cleanly from start without duplicating deletions
        transport.block_on_first_list = False
        pass3 = await run_catalogue_enrichment_maintenance_with_report(
            session_factory=sf2,
            settings=migrated_db,
            storage=_build_storage(),
            clock=lambda: now,
        )
        assert pass3.orphans_deleted == 0
        assert pass3.aborted_due_to_dependency_error is False
    finally:
        await engine2.dispose()
