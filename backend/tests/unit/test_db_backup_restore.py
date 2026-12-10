from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest
from scripts.db_backup_restore import (
    BackupRestoreError,
    SnapshotConsistency,
    build_pg_subprocess_env,
    parse_asyncpg_url,
    run_pg_backup,
    verify_backup_manifest,
    write_backup_manifest,
)

pytestmark = pytest.mark.unit


def test_parse_asyncpg_url_extracts_pg_params_without_exposing_password() -> None:
    parsed = parse_asyncpg_url(
        "postgresql+asyncpg://prod_api:UltraSecret99@rds.eu-west-1.internal:5433/grocery_prod?ssl=require"
    )
    assert parsed.host == "rds.eu-west-1.internal"
    assert parsed.port == 5433
    assert parsed.user == "prod_api"
    assert parsed.database == "grocery_prod"
    assert "UltraSecret99" not in repr(parsed)
    assert "UltraSecret99" not in str(parsed)

    env = build_pg_subprocess_env(parsed, base_env={"PATH": "/usr/bin"})
    assert env["PGPASSWORD"] == "UltraSecret99"
    assert env["PATH"] == "/usr/bin"


def test_backup_manifest_checksum_verifies_and_rejects_tampering(tmp_path: Path) -> None:
    dump_path = tmp_path / "grocery_backup.dump"
    dump_bytes = b"PGDMP-synthetic-test-payload"
    dump_path.write_bytes(dump_bytes)

    manifest_path = write_backup_manifest(
        dump_path=dump_path,
        alembic_revision="0015_worker_heartbeats",
        database_name="grocery_prod",
        row_counts={"orders": 12, "payments": 12},
    )
    assert manifest_path.is_file()
    verified = verify_backup_manifest(dump_path=dump_path, manifest_path=manifest_path)
    assert verified.sha256 == hashlib.sha256(dump_bytes).hexdigest()
    assert verified.alembic_revision == "0015_worker_heartbeats"
    assert verified.size_bytes == len(dump_bytes)

    # Tampering with dump bytes must fail verification before pg_restore ever runs
    dump_path.write_bytes(b"TAMPERED-DUMP-BYTES")
    with pytest.raises(BackupRestoreError, match="checksum mismatch"):
        verify_backup_manifest(dump_path=dump_path, manifest_path=manifest_path)


def test_manifest_rejects_malformed_or_missing_metadata(tmp_path: Path) -> None:
    dump_path = tmp_path / "missing.dump"
    dump_path.write_bytes(b"abc")
    manifest_path = tmp_path / "missing.dump.manifest.json"
    manifest_path.write_text(json.dumps({"sha256": "deadbeef"}), encoding="utf-8")

    with pytest.raises(BackupRestoreError, match=r"missing required field|checksum mismatch"):
        verify_backup_manifest(dump_path=dump_path, manifest_path=manifest_path)


def test_manifest_preserves_observational_snapshot_consistency_metadata(tmp_path: Path) -> None:
    dump_path = tmp_path / "obs.dump"
    dump_path.write_bytes(b"PGDMP-obs")
    manifest_path = write_backup_manifest(
        dump_path=dump_path,
        alembic_revision="0015_worker_heartbeats",
        database_name="grocery_prod",
        row_counts={"orders": 42},
        snapshot_consistency=SnapshotConsistency.OBSERVATIONAL_POST_DUMP,
    )
    verified = verify_backup_manifest(dump_path=dump_path, manifest_path=manifest_path)
    assert verified.snapshot_consistency == SnapshotConsistency.OBSERVATIONAL_POST_DUMP
    assert verified.authoritative_row_counts is False


def _assert_backup_permissions_and_files(
    *,
    dump_path: Path,
    existing_dir: Path,
    restricted_dir: Path,
    nested_dir: Path,
    existing_mode_before: int,
) -> None:
    manifest_file = Path(f"{dump_path}.manifest.json")
    assert dump_path.is_file()
    assert manifest_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(dump_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(manifest_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(restricted_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(nested_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(existing_dir.stat().st_mode) == existing_mode_before


def _assert_failed_backup_cleaned_up(*, failed_dump: Path, backup_dir: Path) -> None:
    assert not failed_dump.exists()
    assert not Path(f"{failed_dump}.manifest.json").exists()
    leftover_tmps = [p for p in backup_dir.iterdir() if ".tmp" in p.name]
    assert leftover_tmps == []


@pytest.mark.asyncio
async def test_backup_permissions_and_cleanup_on_interrupted_failure(tmp_path: Path) -> None:
    existing_dir = tmp_path / "existing_dir"
    existing_dir.mkdir(mode=0o755)
    if os.name != "nt":
        os.chmod(existing_dir, 0o755)
    existing_mode_before = stat.S_IMODE(existing_dir.stat().st_mode)

    new_subdir = existing_dir / "restricted_backups" / "nested"
    dump_path = new_subdir / "prod_snapshot.dump"

    # Successful backup creates new directories with 0700 and dump/manifest with 0600 (POSIX)
    def fake_pg_dump(cmd: list[str], *, env: dict[str, str], label: str) -> None:
        del env, label
        file_arg = next(arg for arg in cmd if arg.startswith("--file="))
        target = Path(file_arg.split("=", 1)[1])
        target.write_bytes(b"PGDMP-mock-bytes")

    async def fake_stats(_url: str) -> tuple[str, dict[str, int]]:
        return "0015_worker_heartbeats", {"orders": 3}

    with (
        patch("scripts.db_backup_restore._require_pg_binary", return_value="/usr/bin/pg_dump"),
        patch("scripts.db_backup_restore._run_subprocess", side_effect=fake_pg_dump),
        patch("scripts.db_backup_restore._collect_db_snapshot_stats", side_effect=fake_stats),
    ):
        manifest = await run_pg_backup(
            database_url="postgresql+asyncpg://u:p@localhost:5432/grocery_test",
            output_path=dump_path,
            use_exported_snapshot=False,
        )

    assert manifest.authoritative_row_counts is False
    assert manifest.snapshot_consistency == SnapshotConsistency.OBSERVATIONAL_POST_DUMP
    _assert_backup_permissions_and_files(
        dump_path=dump_path,
        existing_dir=existing_dir,
        restricted_dir=existing_dir / "restricted_backups",
        nested_dir=new_subdir,
        existing_mode_before=existing_mode_before,
    )

    # Interrupted/failing backup must remove temporary artifacts cleanly
    failed_dump = new_subdir / "failed_snapshot.dump"

    def failing_pg_dump(cmd: list[str], *, env: dict[str, str], label: str) -> None:
        del env, label
        file_arg = next(arg for arg in cmd if arg.startswith("--file="))
        target = Path(file_arg.split("=", 1)[1])
        target.write_bytes(b"PARTIAL-CORRUPT-DATA")
        raise BackupRestoreError("simulated interrupted pg_dump failure")

    with (
        patch("scripts.db_backup_restore._require_pg_binary", return_value="/usr/bin/pg_dump"),
        patch("scripts.db_backup_restore._run_subprocess", side_effect=failing_pg_dump),
        pytest.raises(BackupRestoreError, match="interrupted pg_dump"),
    ):
        await run_pg_backup(
            database_url="postgresql+asyncpg://u:p@localhost:5432/grocery_test",
            output_path=failed_dump,
            use_exported_snapshot=False,
        )

    _assert_failed_backup_cleaned_up(failed_dump=failed_dump, backup_dir=new_subdir)
