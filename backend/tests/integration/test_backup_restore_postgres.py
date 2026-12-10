from __future__ import annotations

import asyncio
import os
import stat
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.database import create_db_engine
from scripts.db_backup_restore import (
    BackupRestoreError,
    SnapshotConsistency,
    parse_asyncpg_url,
    run_pg_backup,
    run_pg_restore,
    verify_restored_database_invariants,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_orders_postgres import _seed_postgres_world
from tests.integration.test_payments_postgres import _run_alembic


def _posix_mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.integration
async def test_postgres_backup_restore_and_recovery_validation(tmp_path: Path) -> None:
    """Validate pg_dump -> SHA-256 manifest -> pg_restore -> Alembic/financial invariants."""
    settings = Settings()
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")

    engine = create_db_engine(settings)
    now = datetime.now(UTC)
    scratch_db = f"grocery_restore_drill_{uuid4().hex[:10]}"
    parsed = parse_asyncpg_url(settings.database_url)
    admin_url = (
        f"postgresql+asyncpg://{parsed.user}:{parsed.password}@{parsed.host}:{parsed.port}/postgres"
    )
    scratch_url = f"postgresql+asyncpg://{parsed.user}:{parsed.password}@{parsed.host}:{parsed.port}/{scratch_db}"

    try:
        async with engine.begin() as conn:
            ids = await _seed_postgres_world(conn, now)
            order_id = uuid4()
            await conn.execute(
                text(
                    """
                    INSERT INTO orders (
                        id, order_number, customer_id, slot_id, fulfilment_type, status,
                        subtotal_incl_vat, vat_total, total_amount, created_at, updated_at
                    )
                    VALUES (
                        :id, 'ORD-BACKUP-1', :cid, :sid, 'DELIVERY', 'DELIVERED',
                        10.00, 0.00, 12.00, :now, :now
                    )
                    """
                ),
                {"id": order_id, "cid": ids["profile_id"], "sid": ids["slot_id"], "now": now},
            )

        dump_path = tmp_path / "staging_snapshot.dump"
        manifest = await run_pg_backup(
            database_url=settings.database_url,
            output_path=dump_path,
        )
        assert dump_path.is_file()
        assert manifest.snapshot_consistency == SnapshotConsistency.EXPORTED_REPEATABLE_READ
        assert manifest.authoritative_row_counts is True
        assert manifest.alembic_revision == "0015_worker_heartbeats"
        assert manifest.row_counts["orders"] == 1
        assert Decimal(str(manifest.size_bytes)) > 0

        # Tampered dump rejection check
        tampered = tmp_path / "tampered.dump"
        tampered.write_bytes(b"corrupted-dump-bytes")
        tampered_manifest = tmp_path / "tampered.dump.manifest.json"
        tampered_manifest.write_text(
            (tmp_path / "staging_snapshot.dump.manifest.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        with pytest.raises(BackupRestoreError, match="checksum mismatch"):
            await run_pg_restore(
                target_database_url=scratch_url,
                dump_path=tampered,
                manifest_path=tampered_manifest,
                confirm_target_db=scratch_db,
            )

        # Create clean scratch DB, restore snapshot, and verify schema + data invariants
        admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with admin_engine.connect() as conn:
                await conn.execute(text(f'CREATE DATABASE "{scratch_db}"'))
        finally:
            await admin_engine.dispose()

        await run_pg_restore(
            target_database_url=scratch_url,
            dump_path=dump_path,
            confirm_target_db=scratch_db,
        )
        report = await verify_restored_database_invariants(
            database_url=scratch_url,
            expected_alembic_revision="0015_worker_heartbeats",
            expected_row_counts=manifest.row_counts,
            authoritative_row_counts=manifest.authoritative_row_counts,
        )
        assert report.alembic_revision == "0015_worker_heartbeats"
        assert report.row_counts["orders"] == 1
        assert report.orphan_payments == 0
        if os.name != "nt":
            assert _posix_mode(dump_path) == 0o600
            assert _posix_mode(Path(f"{dump_path}.manifest.json")) == 0o600

        # Also validate advisory-locked migration runner & check_only verification
        from scripts.migrate_with_lock import acquire_lock_and_migrate

        migrated_revs = await asyncio.gather(
            acquire_lock_and_migrate(settings=settings),
            acquire_lock_and_migrate(settings=settings),
        )
        assert list(migrated_revs) == ["0015_worker_heartbeats", "0015_worker_heartbeats"]
        checked_rev = await acquire_lock_and_migrate(check_only=True, settings=settings)
        assert checked_rev == "0015_worker_heartbeats"
    finally:
        await engine.dispose()
        cleanup_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with cleanup_engine.connect() as conn:
                await conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :db AND pid <> pg_backend_pid()"
                    ),
                    {"db": scratch_db},
                )
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch_db}"'))
        finally:
            await cleanup_engine.dispose()
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_postgres_concurrent_writes_between_dump_and_manifest_never_break_restore(
    tmp_path: Path,
) -> None:
    """Verify restore succeeds cleanly when live writes happen between pg_dump and stats."""
    settings = Settings()
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")

    engine = create_db_engine(settings)
    now = datetime.now(UTC)
    scratch_db = f"grocery_obs_restore_{uuid4().hex[:10]}"
    parsed = parse_asyncpg_url(settings.database_url)
    admin_url = (
        f"postgresql+asyncpg://{parsed.user}:{parsed.password}@{parsed.host}:{parsed.port}/postgres"
    )
    scratch_url = f"postgresql+asyncpg://{parsed.user}:{parsed.password}@{parsed.host}:{parsed.port}/{scratch_db}"

    try:
        async with engine.begin() as conn:
            ids = await _seed_postgres_world(conn, now)
            await conn.execute(
                text(
                    """
                    INSERT INTO orders (
                        id, order_number, customer_id, slot_id, fulfilment_type, status,
                        subtotal_incl_vat, vat_total, total_amount, created_at, updated_at
                    )
                    VALUES (
                        :id, 'ORD-CONC-1', :cid, :sid, 'DELIVERY', 'DELIVERED',
                        10.00, 0.00, 12.00, :now, :now
                    )
                    """
                ),
                {"id": uuid4(), "cid": ids["profile_id"], "sid": ids["slot_id"], "now": now},
            )

        from scripts import db_backup_restore as dbr

        orig_collect = dbr._collect_db_snapshot_stats

        async def _collect_after_concurrent_insert(url: str) -> tuple[str, dict[str, int]]:
            # Simulate a live concurrent order committed right after pg_dump finished
            async with engine.begin() as c_conn:
                await c_conn.execute(
                    text(
                        """
                        INSERT INTO orders (
                            id, order_number, customer_id, slot_id, fulfilment_type, status,
                            subtotal_incl_vat, vat_total, total_amount, created_at, updated_at
                        )
                        VALUES (
                            :id, 'ORD-CONC-2', :cid, :sid, 'DELIVERY', 'CONFIRMED',
                            15.00, 0.00, 15.00, :now, :now
                        )
                        """
                    ),
                    {"id": uuid4(), "cid": ids["profile_id"], "sid": ids["slot_id"], "now": now},
                )
            return await orig_collect(url)

        dump_path = tmp_path / "concurrent_obs.dump"
        with patch.object(
            dbr,
            "_collect_db_snapshot_stats",
            side_effect=_collect_after_concurrent_insert,
        ):
            manifest = await run_pg_backup(
                database_url=settings.database_url,
                output_path=dump_path,
                use_exported_snapshot=False,
            )

        assert manifest.snapshot_consistency == SnapshotConsistency.OBSERVATIONAL_POST_DUMP
        assert manifest.authoritative_row_counts is False
        # Manifest observed post-dump write (2 orders), while dump captured pre-write (1 order)
        assert manifest.row_counts["orders"] == 2

        admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with admin_engine.connect() as conn:
                await conn.execute(text(f'CREATE DATABASE "{scratch_db}"'))
        finally:
            await admin_engine.dispose()

        restored_manifest = await run_pg_restore(
            target_database_url=scratch_url,
            dump_path=dump_path,
            confirm_target_db=scratch_db,
        )
        report = await verify_restored_database_invariants(
            database_url=scratch_url,
            expected_alembic_revision=restored_manifest.alembic_revision,
            expected_row_counts=restored_manifest.row_counts,
            authoritative_row_counts=restored_manifest.authoritative_row_counts,
        )
        assert report.passed is True
        assert report.alembic_revision == "0015_worker_heartbeats"
        assert report.row_counts["orders"] == 1
        assert report.orphan_payments == 0
    finally:
        await engine.dispose()
        cleanup_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with cleanup_engine.connect() as conn:
                await conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :db AND pid <> pg_backend_pid()"
                    ),
                    {"db": scratch_db},
                )
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{scratch_db}"'))
        finally:
            await cleanup_engine.dispose()
        _run_alembic("downgrade", "base")
