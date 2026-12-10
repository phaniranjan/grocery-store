import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from app.config import Settings
from app.core.database import create_db_engine, create_session_factory
from app.core.exceptions import ConflictError, RateLimitExceededError
from app.core.security import UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.auth.rate_limiter import PostgresSlidingWindowRateLimiter
from app.modules.catalogue.enrichment.maintenance import run_catalogue_enrichment_maintenance
from app.modules.catalogue.enrichment.media_ingestion import SafeExternalImageDownloader
from app.modules.catalogue.enrichment.models_domain import (
    DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
    DEFAULT_ALLOWED_IMAGE_LICENSES,
    EnrichableFieldName,
    EnrichmentFieldReviewStatus,
    EnrichmentStatus,
    MarketRelevance,
)
from app.modules.catalogue.enrichment.provider import OpenFoodFactsProvider
from app.modules.catalogue.enrichment.schemas import (
    EnrichmentFieldReviewDecision,
    ReviewEnrichmentRequest,
    TriggerEnrichmentRequest,
)
from app.modules.catalogue.enrichment.service import CatalogueEnrichmentService
from app.modules.catalogue.storage import LocalMediaStorageProvider
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

BACKEND_ROOT = Path(__file__).resolve().parents[2]
_VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    b"\x00\x00\x00\rIDATx\xdac`\x00\x00\x00\x02\x00\x01H\xaf\xa4q"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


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


async def _seed_catalogue_product(
    conn: object,
    *,
    barcode: str | None,
    name: str,
    sku: str,
) -> tuple[UUID, UUID]:
    manager_id = uuid4()
    cat_id = uuid4()
    tax_id = uuid4()
    prod_id = uuid4()

    await conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO users (id, email, password_hash, role, is_active) "
            "VALUES (:id, :email, 'hash', 'STORE_MANAGER', TRUE)"
        ),
        {"id": manager_id, "email": f"mgr-{manager_id.hex[:6]}@store.ie"},
    )
    await conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO categories (id, name, slug, sort_order, is_active) "
            "VALUES (:id, 'Dairy', :slug, 1, TRUE)"
        ),
        {"id": cat_id, "slug": f"dairy-{cat_id.hex[:6]}"},
    )
    await conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO tax_categories (id, code, name, rate, is_active) "
            "VALUES (:id, :code, 'Zero VAT', 0.0000, TRUE)"
        ),
        {"id": tax_id, "code": f"ZERO_{tax_id.hex[:6]}"},
    )
    await conn.execute(  # type: ignore[attr-defined]
        text(
            "INSERT INTO products ("
            "id, category_id, tax_category_id, sku, barcode, name, slug, brand, description, "
            "pricing_unit, unit_display_label, unit_price_incl_vat, deposit_amount_eur, "
            "allergens, dietary_tags, is_age_restricted, is_active"
            ") VALUES ("
            ":id, :cat_id, :tax_id, :sku, :barcode, :name, :slug, 'Internal Brand', 'Orig', "
            "'UNIT', '250g', 2.99, 0.00, '{}'::text[], '{}'::text[], FALSE, TRUE"
            ")"
        ),
        {
            "id": prod_id,
            "cat_id": cat_id,
            "tax_id": tax_id,
            "sku": sku,
            "barcode": barcode,
            "name": name,
            "slug": f"prod-{prod_id.hex[:6]}",
        },
    )
    return manager_id, prod_id


@pytest.mark.integration
async def test_postgres_enrichment_constraints_concurrency_and_image_compensation(
    migrated_db: Settings,
    tmp_path: Path,
) -> None:
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    storage = LocalMediaStorageProvider(tmp_path)

    async def public_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    async def off_handler(request: httpx.Request) -> httpx.Response:
        if "0012345678905" in str(request.url) or "012345678905" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "status": 1,
                    "product": {
                        "code": "0012345678905",
                        "product_name_en": "Kerrygold Pure Butter 250g",
                        "brands": "Kerrygold",
                        "ingredients_text_en": "Pasteurised Cream (Milk), Salt.",
                        "allergens_tags": ["en:milk"],
                        "countries_tags": ["en:ireland"],
                        "countries": "Ireland",
                        "origins_tags": ["en:ireland"],
                        "manufacturing_places": "Cork, Ireland",
                        "nutriments": {"energy-kcal_100g": 717, "fat_100g": 82},
                        "image_front_url": "https://images.openfoodfacts.org/images/products/001/butter.png",
                        "image_license": "cc-by-sa-3.0",
                        "image_attribution": "Contributor @dublin",
                    },
                },
            )
        return httpx.Response(404, json={"status": 0})

    try:
        async with engine.begin() as conn:
            # Store 12-digit UPC-A with leading zero on product row
            manager_id, product_id = await _seed_catalogue_product(
                conn,
                barcode="012345678905",
                name="Butter 250g",
                sku="BUTTER-UPCA",
            )

        provider = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStoreIntegration/1.0",
            allow_external_images=True,
            client=httpx.AsyncClient(transport=httpx.MockTransport(off_handler)),
        )
        downloader = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=1024 * 1024,
            resolver_fn=public_resolver,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(
                        200,
                        headers={"Content-Type": "image/png"},
                        content=_VALID_PNG_BYTES,
                    )
                )
            ),
        )
        service = CatalogueEnrichmentService(
            uow_factory=uow_factory,
            provider=provider,
            media_storage=storage,
            image_downloader=downloader,
            allow_external_images=True,
        )

        # Lookup using 13-digit leading-zero equivalent "0012345678905" matches UPC-A "012345678905"
        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(barcode="0012345678905"),
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address="127.0.0.1",
            request_id="req-pg-1",
        )
        assert staged.product_id == product_id
        assert staged.market_relevance == MarketRelevance.IRISH_MARKET
        assert staged.status == EnrichmentStatus.PENDING

        # DB partial unique index blocks inserting a second PENDING row for (provider, product_id)
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO catalogue_enrichments ("
                        "product_id, provider, provider_product_id, barcode, market_relevance, "
                        "database_license, database_attribution, raw_snapshot_expires_at, "
                        "status, fetched_at"
                        ") VALUES ("
                        ":pid, 'openfoodfacts', '0012345678905', '0012345678905', 'IRISH_MARKET', "
                        "'ODbL-1.0', 'OFF', now() + interval '1 day', 'PENDING', now()"
                        ")"
                    ),
                    {"pid": product_id},
                )

        # Concurrent conflicting reviews serialize cleanly: one wins, one fails 409
        approve_brand = ReviewEnrichmentRequest(
            decisions=[
                EnrichmentFieldReviewDecision(
                    field_name=EnrichableFieldName.BRAND, decision="APPROVE"
                )
            ]
        )
        reject_brand = ReviewEnrichmentRequest(
            decisions=[
                EnrichmentFieldReviewDecision(
                    field_name=EnrichableFieldName.BRAND, decision="REJECT"
                )
            ]
        )
        results = await asyncio.gather(
            service.review_enrichment(
                staged.id,
                approve_brand,
                actor_user_id=manager_id,
                actor_role=UserRole.STORE_MANAGER,
                ip_address=None,
                request_id="conc-1",
            ),
            service.review_enrichment(
                staged.id,
                reject_brand,
                actor_user_id=manager_id,
                actor_role=UserRole.STORE_MANAGER,
                ip_address=None,
                request_id="conc-2",
            ),
            return_exceptions=True,
        )
        conflict_count = sum(1 for r in results if isinstance(r, ConflictError))
        success_count = sum(1 for r in results if not isinstance(r, BaseException))
        assert conflict_count == 1
        assert success_count == 1

        # Concurrent product edit triggers optimistic concurrency rollback & image compensation
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE products SET ingredients_text = 'Direct Internal Edit' WHERE id = :pid"
                ),
                {"pid": product_id},
            )

        with pytest.raises(ConflictError, match="changed after enrichment staging"):
            await service.review_enrichment(
                staged.id,
                ReviewEnrichmentRequest(
                    decisions=[
                        EnrichmentFieldReviewDecision(
                            field_name=EnrichableFieldName.IMAGE, decision="APPROVE"
                        ),
                        EnrichmentFieldReviewDecision(
                            field_name=EnrichableFieldName.INGREDIENTS_TEXT, decision="APPROVE"
                        ),
                    ]
                ),
                actor_user_id=manager_id,
                actor_role=UserRole.STORE_MANAGER,
                ip_address=None,
                request_id="stale-img-1",
            )

        # No leaked media file on disk and no media asset in DB
        assert list((tmp_path / "products").rglob("*.*")) == []
        async with engine.connect() as conn:
            asset_count = await conn.scalar(text("SELECT count(*) FROM catalogue_media_assets"))
            assert asset_count == 0
            audit_rows = (
                await conn.execute(
                    text(
                        "SELECT action, after_state FROM audit_logs "
                        "WHERE entity_id = :eid ORDER BY created_at ASC"
                    ),
                    {"eid": staged.id},
                )
            ).all()
            assert [row[0] for row in audit_rows] == [
                "CATALOGUE_ENRICHMENT_STAGED",
                "CATALOGUE_ENRICHMENT_REVIEWED",
            ]
            for _action, after_state in audit_rows:
                assert "raw_snapshot" not in (after_state or {})

        # Fresh trigger supersedes open record and allows clean image approval
        refreshed = await service.trigger_enrichment(
            TriggerEnrichmentRequest(barcode="0012345678905", refresh=True),
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="req-refresh",
        )
        approved_img = await service.review_enrichment(
            refreshed.id,
            ReviewEnrichmentRequest(
                decisions=[
                    EnrichmentFieldReviewDecision(
                        field_name=EnrichableFieldName.IMAGE, decision="APPROVE"
                    ),
                    EnrichmentFieldReviewDecision(
                        field_name=EnrichableFieldName.NUTRITION_INFO, decision="APPROVE"
                    ),
                ]
            ),
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="req-img-ok",
        )
        by_field = {f.field_name: f for f in approved_img.fields}
        assert (
            by_field[EnrichableFieldName.IMAGE].review_status
            == EnrichmentFieldReviewStatus.APPROVED
        )
        assert (
            by_field[EnrichableFieldName.NUTRITION_INFO].review_status
            == EnrichmentFieldReviewStatus.APPROVED
        )
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_enrichment_retention_purge_and_multi_instance_rate_limiter(
    migrated_db: Settings,
    tmp_path: Path,
) -> None:
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    now = datetime.now(UTC)

    try:
        async with engine.begin() as conn:
            expired_id = uuid4()
            active_id = uuid4()
            for row_id, barcode, expires_at in (
                (expired_id, "00123457", now - timedelta(days=2)),
                (active_id, "5391516590013", now + timedelta(days=10)),
            ):
                await conn.execute(
                    text(
                        "INSERT INTO catalogue_enrichments ("
                        "id, provider, provider_product_id, barcode, market_relevance, "
                        "database_license, database_attribution, normalized_payload, raw_snapshot, "
                        "raw_snapshot_expires_at, status, fetched_at"
                        ") VALUES ("
                        ":id, 'openfoodfacts', :bc, :bc, 'UNKNOWN', 'ODbL-1.0', 'OFF', "
                        '\'{"summary": "kept"}\'::jsonb, \'{"raw": "payload"}\'::jsonb, '
                        ":expires_at, 'REJECTED', now()"
                        ")"
                    ),
                    {"id": row_id, "bc": barcode, "expires_at": expires_at},
                )

        cleaned = await run_catalogue_enrichment_maintenance(
            session_factory=session_factory,
            settings=migrated_db.model_copy(update={"media_local_root": str(tmp_path)}),
        )
        assert cleaned == 1

        async with engine.connect() as conn:
            exp_row = (
                await conn.execute(
                    text(
                        "SELECT raw_snapshot, raw_snapshot_purged_at, normalized_payload "
                        "FROM catalogue_enrichments WHERE id = :id"
                    ),
                    {"id": expired_id},
                )
            ).one()
            assert exp_row[0] is None
            assert exp_row[1] is not None
            assert exp_row[2] == {"summary": "kept"}

            act_row = (
                await conn.execute(
                    text(
                        "SELECT raw_snapshot, raw_snapshot_purged_at "
                        "FROM catalogue_enrichments WHERE id = :id"
                    ),
                    {"id": active_id},
                )
            ).one()
            assert act_row[0] == {"raw": "payload"}
            assert act_row[1] is None

        # Multi-instance distributed rate limiter shares PostgreSQL quota across providers
        http_calls = 0

        async def ok_handler(_req: httpx.Request) -> httpx.Response:
            nonlocal http_calls
            http_calls += 1
            return httpx.Response(404, json={"status": 0})

        shared_limiter_a = PostgresSlidingWindowRateLimiter(
            uow_factory=uow_factory, max_requests=2, window_seconds=60
        )
        shared_limiter_b = PostgresSlidingWindowRateLimiter(
            uow_factory=uow_factory, max_requests=2, window_seconds=60
        )
        provider_a = OpenFoodFactsProvider(
            rate_limiter=shared_limiter_a,
            client=httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)),
        )
        provider_b = OpenFoodFactsProvider(
            rate_limiter=shared_limiter_b,
            client=httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)),
        )
        await provider_a.fetch_by_barcode("00123457")
        await provider_b.fetch_by_barcode("5391516590013")
        with pytest.raises(RateLimitExceededError):
            await provider_a.fetch_by_barcode("012345678905")
        assert http_calls == 2
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_concurrent_retry_claims_ownership_and_prevents_duplicate_lookup(
    migrated_db: Settings,
) -> None:
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731

    lookup_calls = 0
    retry_entered = asyncio.Event()
    retry_release = asyncio.Event()
    fail_mode = True

    async def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal lookup_calls
        lookup_calls += 1
        if fail_mode:
            return httpx.Response(503)
        retry_entered.set()
        await retry_release.wait()
        return httpx.Response(
            200,
            json={
                "status": 1,
                "product": {
                    "code": "5391516590013",
                    "product_name_en": "Recovered Irish Milk 1L",
                    "brands": "Glenisk",
                    "countries_tags": ["en:ireland"],
                },
            },
        )

    try:
        async with engine.begin() as conn:
            manager_id, product_id = await _seed_catalogue_product(
                conn,
                barcode="5391516590013",
                name="Milk 1L",
                sku="MILK-CONC-RETRY",
            )

        provider = OpenFoodFactsProvider(
            base_url="https://world.openfoodfacts.org",
            user_agent="GroceryStoreIntegration/1.0",
            max_retries=0,
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        service = CatalogueEnrichmentService(uow_factory=uow_factory, provider=provider)
        failed = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product_id),
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="init-fail",
        )
        assert failed.status == EnrichmentStatus.FAILED

        fail_mode = False
        lookup_calls = 0
        task1 = asyncio.create_task(
            service.retry_enrichment(
                failed.id,
                actor_user_id=manager_id,
                actor_role=UserRole.STORE_MANAGER,
                ip_address=None,
                request_id="pg-retry-1",
            )
        )
        await retry_entered.wait()

        # Concurrent retry while first retry owns RETRYING lease gets 409 immediately
        with pytest.raises(ConflictError, match="already in progress"):
            await service.retry_enrichment(
                failed.id,
                actor_user_id=manager_id,
                actor_role=UserRole.STORE_MANAGER,
                ip_address=None,
                request_id="pg-retry-2",
            )

        retry_release.set()
        recovered = await task1
        assert recovered.status == EnrichmentStatus.PENDING
        assert recovered.retry_count == 1
        assert lookup_calls == 1
    finally:
        await engine.dispose()
