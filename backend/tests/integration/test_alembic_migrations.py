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
    "catalogue_media_assets",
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
    "delivery_attempts",
    "collection_fulfilments",
    "payments",
    "refunds",
    "webhook_events",
    "idempotency_keys",
    "promotion_redemptions",
    "local_simulated_payment_intents",
    "device_tokens",
    "outbox_jobs",
    "reconciliation_runs",
    "audit_logs",
    "rate_limit_events",
    "suppliers",
    "supplier_products",
    "purchase_orders",
    "purchase_order_items",
    "goods_receipts",
    "goods_receipt_items",
    "refund_requests",
    "refund_request_items",
    "return_requests",
    "return_items",
    "loyalty_program_configs",
    "loyalty_accounts",
    "loyalty_transactions",
    "customer_notification_preferences",
    "marketing_consent_history",
    "notifications",
    "notification_delivery_attempts",
    "catalogue_enrichments",
    "catalogue_enrichment_fields",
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
            assert revision == "0013_catalogue_enrichment"

            engagement_triggers = set(
                (
                    await conn.scalars(
                        text(
                            "SELECT tgname FROM pg_trigger "
                            "WHERE NOT tgisinternal "
                            "AND tgrelid = 'marketing_consent_history'::regclass"
                        )
                    )
                ).all()
            )
            assert "trg_marketing_consent_history_immutable" in engagement_triggers

            loyalty_triggers = set(
                (
                    await conn.scalars(
                        text(
                            "SELECT tgname FROM pg_trigger "
                            "WHERE NOT tgisinternal AND tgrelid = 'loyalty_transactions'::regclass"
                        )
                    )
                ).all()
            )
            assert "trg_loyalty_transactions_immutable" in loyalty_triggers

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
                "ix_products_brand_trgm",
                "ix_products_search_tsv",
                "ix_slots_date_type",
                "ix_stock_reservations_active_exp",
                "ix_outbox_jobs_poll",
                "ix_outbox_jobs_stuck",
                "ix_audit_logs_entity",
                "ix_rate_limit_events_bucket_created",
                "ix_rate_limit_events_created_at",
                "ix_products_barcode",
                "uq_catalogue_enrichments_pending_product",
                "ix_catalogue_enrichment_fields_enrichment_status",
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
                "ck_cart_items_unit_price_snapshot_eur",
                "ck_cart_items_deposit_snapshot_eur",
                "ck_cart_items_tax_rate_snapshot",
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
        with pytest.raises(IntegrityError, match="ck_store_settings_tax_confirmed"):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO store_settings (id, store_name, tax_config_confirmed) "
                        "VALUES (1, 'Dublin Grocery', TRUE)"
                    )
                )

        # Verify store_settings singleton constraint (id must equal 1)
        with pytest.raises(IntegrityError, match="ck_store_settings_singleton"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("INSERT INTO store_settings (id, store_name) VALUES (2, 'Second Store')")
                )

        # Verify fulfilment slot capacity guard (reserved_count <= max_orders)
        with pytest.raises(IntegrityError, match="ck_fulfilment_slots_reserved_count"):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO fulfilment_slots ("
                        "id, slot_type, slot_date, starts_at, ends_at, cutoff_at, "
                        "max_orders, reserved_count"
                        ") VALUES ("
                        ":id, 'DELIVERY', DATE '2026-12-04', "
                        "TIMESTAMPTZ '2026-12-04T09:00:00Z', "
                        "TIMESTAMPTZ '2026-12-04T10:00:00Z', "
                        "TIMESTAMPTZ '2026-12-04T07:00:00Z', 5, 6)"
                    ),
                    {"id": uuid4()},
                )

        # Seed minimal valid parent records to verify order-scoped CHECK constraints
        user_id = uuid4()
        customer_id = uuid4()
        category_id = uuid4()
        tax_category_id = uuid4()
        product_id = uuid4()
        slot_id = uuid4()
        order_id = uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role) "
                    "VALUES (:id, 'neg-test@example.com', 'hash', 'CUSTOMER')"
                ),
                {"id": user_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO customer_profiles (id, user_id, first_name, last_name, phone) "
                    "VALUES (:id, :user_id, 'Test', 'Customer', '+353870000000')"
                ),
                {"id": customer_id, "user_id": user_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO categories (id, name, slug) "
                    "VALUES (:id, 'Dairy', 'dairy-neg-test')"
                ),
                {"id": category_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate) "
                    "VALUES (:id, 'ZERO_NEG', 'Zero Rate', 0.0000)"
                ),
                {"id": tax_category_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO products ("
                    "id, category_id, tax_category_id, sku, name, slug, "
                    "unit_display_label, unit_price_incl_vat"
                    ") VALUES ("
                    ":id, :category_id, :tax_category_id, 'SKU-NEG-1', "
                    "'Whole Milk', 'whole-milk-neg-1', '1L', 1.49)"
                ),
                {
                    "id": product_id,
                    "category_id": category_id,
                    "tax_category_id": tax_category_id,
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO fulfilment_slots ("
                    "id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders"
                    ") VALUES ("
                    ":id, 'DELIVERY', DATE '2026-12-04', "
                    "TIMESTAMPTZ '2026-12-04T11:00:00Z', "
                    "TIMESTAMPTZ '2026-12-04T12:00:00Z', "
                    "TIMESTAMPTZ '2026-12-04T09:00:00Z', 10)"
                ),
                {"id": slot_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO orders ("
                    "id, order_number, customer_id, slot_id, fulfilment_type, status, "
                    "subtotal_incl_vat, vat_total, total_amount"
                    ") VALUES ("
                    ":id, 'ORD-NEG-0001', :customer_id, :slot_id, 'DELIVERY', "
                    "'PENDING_PAYMENT', 10.00, 0.00, 10.00)"
                ),
                {"id": order_id, "customer_id": customer_id, "slot_id": slot_id},
            )

        # Verify stock reservation positive quantity guard (qty > 0)
        with pytest.raises(IntegrityError, match="ck_stock_reservations_qty"):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO stock_reservations ("
                        "id, order_id, product_id, qty, status, expires_at"
                        ") VALUES ("
                        ":id, :order_id, :product_id, 0, 'ACTIVE', "
                        "TIMESTAMPTZ '2026-12-04T11:30:00Z')"
                    ),
                    {"id": uuid4(), "order_id": order_id, "product_id": product_id},
                )

        # Verify payments EUR-only currency constraint (currency = 'EUR')
        with pytest.raises(IntegrityError, match="ck_payments_currency"):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO payments ("
                        "id, order_id, stripe_payment_intent_id, status, "
                        "amount_authorized, currency"
                        ") VALUES ("
                        ":id, :order_id, 'pi_neg_test_001', 'REQUIRES_PAYMENT', 10.00, 'USD')"
                    ),
                    {"id": uuid4(), "order_id": order_id},
                )

        # Verify stepping back one revision returns cleanly to 0010_refund_requests_and_returns
        _run_alembic("downgrade", "-1")

        async with engine.connect() as conn:
            revision_step_down = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert revision_step_down == "0011_loyalty_and_rewards"
            tables_after_step_down = set(
                (
                    await conn.scalars(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).all()
            )
            assert {
                "customer_notification_preferences",
                "marketing_consent_history",
                "notifications",
                "notification_delivery_attempts",
            }.isdisjoint(tables_after_step_down)

        # Verify clean downgrade removes all schema objects, indexes, trigger, and function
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

            indexes_after_down = set(
                (
                    await conn.scalars(
                        text(
                            "SELECT indexname FROM pg_indexes "
                            "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
                        )
                    )
                ).all()
            )
            assert indexes_after_down == set()

            constraints_after_down = set(
                (
                    await conn.scalars(
                        text(
                            "SELECT c.conname FROM pg_constraint c "
                            "JOIN pg_namespace ns ON ns.oid = c.connamespace "
                            "JOIN pg_class tbl ON tbl.oid = c.conrelid "
                            "WHERE ns.nspname = 'public' AND tbl.relname <> 'alembic_version'"
                        )
                    )
                ).all()
            )
            assert constraints_after_down == set()

            triggers_after_down = set(
                (
                    await conn.scalars(
                        text(
                            "SELECT t.tgname FROM pg_trigger t "
                            "JOIN pg_class tbl ON tbl.oid = t.tgrelid "
                            "JOIN pg_namespace ns ON ns.oid = tbl.relnamespace "
                            "WHERE ns.nspname = 'public' AND NOT t.tgisinternal"
                        )
                    )
                ).all()
            )
            assert triggers_after_down == set()

            functions_after_down = set(
                (
                    await conn.scalars(
                        text(
                            "SELECT p.proname FROM pg_proc p "
                            "JOIN pg_namespace ns ON ns.oid = p.pronamespace "
                            "WHERE ns.nspname = 'public' "
                            "AND p.proname IN ("
                            "'prevent_audit_logs_mutation', "
                            "'enforce_return_inspection_exact_qty', "
                            "'prevent_loyalty_transactions_mutation', "
                            "'prevent_marketing_consent_history_mutation'"
                            ")"
                        )
                    )
                ).all()
            )
            assert functions_after_down == set()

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
            assert revision_reup == "0013_catalogue_enrichment"

        # Verify single-step downgrade from 0013 returns cleanly to 0012_customer_engagement
        _run_alembic("downgrade", "-1")
        async with engine.connect() as conn:
            revision_step_down = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            assert revision_step_down == "0012_customer_engagement"

        _run_alembic("upgrade", "head")
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_alembic_0012_legacy_consent_migration_preserves_unknown_grant_time(
    clean_alembic_db: None,
) -> None:
    """Verify migration 0012 backfills legacy profiles without fabricating timestamps."""
    engine = create_db_engine(Settings())
    opted_in_user_id = uuid4()
    opted_in_profile_id = uuid4()
    opted_out_user_id = uuid4()
    opted_out_profile_id = uuid4()
    try:
        _run_alembic("upgrade", "0011_loyalty_and_rewards")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO users (
                        id, email, password_hash, role, is_active, created_at, updated_at
                    )
                    VALUES
                      (:u1, 'legacy-in@test.ie', 'hash', 'CUSTOMER', TRUE,
                       '2025-05-01T10:00:00+00:00', '2026-01-15T12:00:00+00:00'),
                      (:u2, 'legacy-out@test.ie', 'hash', 'CUSTOMER', TRUE,
                       '2025-06-01T10:00:00+00:00', '2026-02-01T12:00:00+00:00')
                    """
                ),
                {"u1": opted_in_user_id, "u2": opted_out_user_id},
            )
            await conn.execute(
                text(
                    """
                    INSERT INTO customer_profiles (
                        id, user_id, first_name, last_name, phone,
                        default_substitution_pref, marketing_opt_in, created_at, updated_at
                    )
                    VALUES
                      (:p1, :u1, 'Legacy', 'OptedIn', '+353870000001',
                       'ALLOW_SIMILAR', TRUE,
                       '2025-05-01T10:00:00+00:00', '2026-01-15T12:00:00+00:00'),
                      (:p2, :u2, 'Legacy', 'OptedOut', '+353870000002',
                       'ALLOW_SIMILAR', FALSE,
                       '2025-06-01T10:00:00+00:00', '2026-02-01T12:00:00+00:00')
                    """
                ),
                {
                    "p1": opted_in_profile_id,
                    "u1": opted_in_user_id,
                    "p2": opted_out_profile_id,
                    "u2": opted_out_user_id,
                },
            )

        _run_alembic("upgrade", "head")

        async with engine.connect() as conn:
            pref_in = (
                (
                    await conn.execute(
                        text(
                            "SELECT transactional_email_enabled, marketing_email_consent, "
                            "marketing_consent_granted_at, marketing_consent_withdrawn_at, "
                            "marketing_consent_source "
                            "FROM customer_notification_preferences WHERE customer_id = :cid"
                        ),
                        {"cid": opted_in_profile_id},
                    )
                )
                .mappings()
                .one()
            )
            assert pref_in["transactional_email_enabled"] is True
            assert pref_in["marketing_email_consent"] is True
            assert pref_in["marketing_consent_granted_at"] is None
            assert pref_in["marketing_consent_withdrawn_at"] is None
            assert pref_in["marketing_consent_source"] == "LEGACY_PROFILE"

            pref_out = (
                (
                    await conn.execute(
                        text(
                            "SELECT transactional_email_enabled, marketing_email_consent, "
                            "marketing_consent_granted_at, marketing_consent_withdrawn_at, "
                            "marketing_consent_source "
                            "FROM customer_notification_preferences WHERE customer_id = :cid"
                        ),
                        {"cid": opted_out_profile_id},
                    )
                )
                .mappings()
                .one()
            )
            assert pref_out["transactional_email_enabled"] is True
            assert pref_out["marketing_email_consent"] is False
            assert pref_out["marketing_consent_granted_at"] is None
            assert pref_out["marketing_consent_withdrawn_at"] is None
            assert pref_out["marketing_consent_source"] is None

            fabricated_history_count = await conn.scalar(
                text(
                    "SELECT count(*) FROM marketing_consent_history WHERE customer_id IN (:p1, :p2)"
                ),
                {"p1": opted_in_profile_id, "p2": opted_out_profile_id},
            )
            assert fabricated_history_count == 0
    finally:
        await engine.dispose()
