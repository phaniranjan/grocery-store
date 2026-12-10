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

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        parsed = urlsplit(str(request.url))
        parts = parsed.path.lstrip("/").split("/", 1)
        obj_key = parts[1] if len(parts) > 1 else ""

        if request.method == "GET" and "list-type=2" in parsed.query:
            self.list_calls += 1
            if self.block_on_first_list and self.list_calls == 1:
                self.list_entered.set()
                await self.list_release.wait()
            qs = parse_qs(parsed.query)
            prefix = qs.get("prefix", [""])[0]
            matching = sorted(k for k in self.objects if k.startswith(prefix))
            contents_xml = "".join(
                f"<Contents><Key>{k}</Key>"
                f"<LastModified>{self.objects[k][2].strftime('%Y-%m-%dT%H:%M:%S.000Z')}</LastModified>"
                f"<Size>{len(self.objects[k][0])}</Size></Contents>"
                for k in matching
            )
            xml_body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<IsTruncated>false</IsTruncated>{contents_xml}</ListBucketResult>"
            )
            return httpx.Response(200, content=xml_body.encode("utf-8"))

        if request.method == "HEAD":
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
