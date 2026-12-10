from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from scripts.db_backup_restore import (
    BackupRestoreError,
    build_pg_subprocess_env,
    parse_asyncpg_url,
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
