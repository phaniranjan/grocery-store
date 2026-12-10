import configparser
import io
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

BACKEND_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.unit
def test_alembic_ini_has_no_hardcoded_database_credentials() -> None:
    parser = configparser.ConfigParser()
    parser.read(BACKEND_ROOT / "alembic.ini", encoding="utf-8")

    assert parser.get("alembic", "script_location") == "alembic"
    assert parser.get("alembic", "sqlalchemy.url", fallback="").strip() == ""


@pytest.mark.unit
def test_alembic_env_integrates_base_metadata_and_settings() -> None:
    env_source = (BACKEND_ROOT / "alembic" / "env.py").read_text(encoding="utf-8")

    assert "from app.core.database import Base" in env_source
    assert "from app.config import Settings" in env_source
    assert "target_metadata = Base.metadata" in env_source
    assert "async_engine_from_config" in env_source


@pytest.mark.unit
def test_alembic_has_single_head_and_generates_offline_sql() -> None:
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    cfg.set_main_option(
        "sqlalchemy.url",
        "postgresql+asyncpg://user:pass@localhost:5432/grocery_store_test",
    )

    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert heads == ["0015_worker_heartbeats"]
    for rev in script.walk_revisions():
        assert len(rev.revision) <= 32, f"Alembic revision '{rev.revision}' exceeds 32 chars"

    buffer = io.StringIO()
    cfg.output_buffer = buffer
    command.upgrade(cfg, "head", sql=True)
    sql_output = buffer.getvalue()

    assert "CREATE EXTENSION IF NOT EXISTS pgcrypto" in sql_output
    assert "CREATE TABLE audit_logs" in sql_output
    assert "CREATE TABLE rate_limit_events" in sql_output
    assert "unit_price_snapshot_eur" in sql_output
    assert "ix_refunds_pending_lease" in sql_output
    assert "CREATE TABLE delivery_attempts" in sql_output
    assert "uq_reconciliation_runs_period_window" in sql_output
    assert "CREATE TABLE local_simulated_payment_intents" in sql_output
    assert "CREATE TABLE catalogue_media_assets" in sql_output
    assert "CREATE TABLE suppliers" in sql_output
    assert "CREATE TABLE purchase_orders" in sql_output
    assert "CREATE TABLE goods_receipts" in sql_output
    assert "RETURN_RESTOCK" in sql_output
    assert "CREATE TABLE refund_requests" in sql_output
    assert "CREATE TABLE return_requests" in sql_output
    assert "CREATE TABLE loyalty_program_configs" in sql_output
    assert "CREATE TABLE loyalty_accounts" in sql_output
    assert "CREATE TABLE loyalty_transactions" in sql_output
    assert "CREATE TRIGGER trg_loyalty_transactions_immutable" in sql_output
    assert "CREATE TABLE customer_notification_preferences" in sql_output
    assert "CREATE TABLE marketing_consent_history" in sql_output
    assert "CREATE TABLE notifications" in sql_output
    assert "CREATE TABLE notification_delivery_attempts" in sql_output
    assert "CREATE TRIGGER trg_marketing_consent_history_immutable" in sql_output
    assert "CREATE TRIGGER trg_audit_logs_immutable" in sql_output
    assert "CREATE TABLE catalogue_enrichments" in sql_output
    assert "CREATE TABLE catalogue_enrichment_fields" in sql_output
    assert "ix_products_barcode" in sql_output
    assert "CREATE TABLE catalogue_media_scan_checkpoints" in sql_output
    assert "ix_catalogue_media_assets_created_id" in sql_output
    assert "CREATE TABLE worker_heartbeats" in sql_output
    assert "ix_outbox_jobs_pending_created" in sql_output
