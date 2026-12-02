import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.database import create_db_engine
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

BACKEND_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_TABLES = {
    "users",
    "refresh_tokens",
    "password_reset_tokens",
    "customer_profiles",
    "customer_addresses",
    "categories",
    "tax_categories",
    "products",
    "inventory_items",
    "inventory_movements",
    "store_settings",
    "promotions",
    "carts",
    "cart_items",
    "fulfilment_slots",
    "orders",
    "order_items",
    "stock_reservations",
    "substitution_records",
    "order_status_history",
    "delivery_fulfilments",
    "collection_fulfilments",
    "payments",
    "refunds",
    "webhook_events",
    "idempotency_keys",
    "promotion_redemptions",
    "device_tokens",
    "outbox_jobs",
    "reconciliation_runs",
    "audit_logs",
}


def _run_alembic(*args: str) -> None:
    alembic_exe = Path(sys.executable).with_name("alembic")
    cmd = (
        [str(alembic_exe), *args]
        if alembic_exe.exists()
        else [sys.executable, "-m", "alembic", *args]
    )
    subprocess.run(cmd, cwd=BACKEND_ROOT, check=True, capture_output=True, text=True)


@pytest.fixture
async def clean_alembic_db() -> AsyncIterator[None]:
    """Ensure a clean PostgreSQL schema before and after Alembic migration testing."""
    _run_alembic("downgrade", "base")
    try:
        yield
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_alembic_upgrade_downgrade_and_schema_invariants(
    clean_alembic_db: None,
) -> None:
    settings = Settings()
    engine = create_db_engine(settings)

    try:
        async with engine.connect() as conn:
            tables_before = await conn.scalars(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
            assert EXPECTED_TABLES.isdisjoint(set(tables_before.all()))

        _run_alembic("upgrade", "head")

        async with engine.connect() as conn:
            tables = set(
                (
                    await conn.scalars(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).all()
            )
            assert EXPECTED_TABLES.issubset(tables)
            assert "alembic_version" in tables

            revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert revision == "0001_initial_schema"

            extensions = set((await conn.scalars(text("SELECT extname FROM pg_extension"))).all())
            assert {"pgcrypto", "pg_trgm"}.issubset(extensions)

            indexes = set(
                (
                    await conn.scalars(
                        text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
                    )
                ).all()
            )
            assert {
                "uq_customer_addresses_default",
                "ix_products_name_trgm",
                "ix_products_search_tsv",
                "ix_slots_date_type",
                "ix_stock_reservations_active_exp",
                "ix_outbox_jobs_poll",
                "ix_outbox_jobs_stuck",
                "ix_audit_logs_entity",
            }.issubset(indexes)

            constraints = set(
                (
                    await conn.scalars(
                        text(
                            "SELECT conname FROM pg_constraint "
                            "JOIN pg_namespace ns ON ns.oid = connamespace "
                            "WHERE ns.nspname = 'public'"
                        )
                    )
                ).all()
            )
            assert {
                "ck_store_settings_tax_confirmed",
                "uq_stock_reservations_order_product",
                "ck_webhook_events_processed_at",
                "ck_inventory_items_reserved_qty",
                "ck_payments_amount_refunded",
                "ck_fulfilment_slots_reserved_count",
                "ck_outbox_jobs_status",
                "ck_idempotency_keys_status",
            }.issubset(constraints)

            triggers = set(
                (
                    await conn.scalars(
                        text(
                            "SELECT tgname FROM pg_trigger "
                            "WHERE NOT tgisinternal AND tgrelid = 'audit_logs'::regclass"
                        )
                    )
                ).all()
            )
            assert "trg_audit_logs_immutable" in triggers

        # Verify append-only audit_logs trigger blocks UPDATE and DELETE
        audit_id = uuid4()
        entity_id = uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO audit_logs (id, action, entity_type, entity_id) "
                    "VALUES (:id, 'TEST_ACTION', 'SYSTEM', :entity_id)"
                ),
                {"id": audit_id, "entity_id": entity_id},
            )

        with pytest.raises(DBAPIError, match="append-only"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE audit_logs SET action = 'TAMPERED' WHERE id = :id"),
                    {"id": audit_id},
                )

        with pytest.raises(DBAPIError, match="append-only"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("DELETE FROM audit_logs WHERE id = :id"),
                    {"id": audit_id},
                )

        # Verify store_settings explicit tax confirmation guard
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO store_settings (id, store_name, tax_config_confirmed) "
                        "VALUES (1, 'Dublin Grocery', TRUE)"
                    )
                )

        # Verify clean downgrade removes all schema objects and trigger
        _run_alembic("downgrade", "base")

        async with engine.connect() as conn:
            tables_after_down = set(
                (
                    await conn.scalars(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).all()
            )
            assert EXPECTED_TABLES.isdisjoint(tables_after_down)

        # Verify re-upgrade succeeds cleanly
        _run_alembic("upgrade", "head")

        async with engine.connect() as conn:
            tables_after_reup = set(
                (
                    await conn.scalars(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).all()
            )
            assert EXPECTED_TABLES.issubset(tables_after_reup)
            revision_reup = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert revision_reup == "0001_initial_schema"
    finally:
        await engine.dispose()
