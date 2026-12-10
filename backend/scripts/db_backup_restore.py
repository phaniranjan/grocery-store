"""PostgreSQL backup, SHA-256 verification, restore, and invariant checker.

Executes `pg_dump` / `pg_restore` passing `PGPASSWORD` via subprocess environment
only (never on command lines or in logs), writes a `.manifest.json` SHA-256 digest
alongside each `.dump` file, verifies integrity before restore, and validates schema
and financial invariants after restore.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from app.config import get_settings
from app.core.logging import redact_sensitive_text
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

_CORE_INVARIANT_TABLES = (
    "users",
    "products",
    "orders",
    "payments",
    "refunds",
    "loyalty_transactions",
    "outbox_jobs",
    "catalogue_media_assets",
    "worker_heartbeats",
)


class BackupRestoreError(RuntimeError):
    """Raised when backup creation, checksum verification, restore, or invariant checks fail."""


@dataclass(frozen=True, slots=True)
class ParsedPgConnection:
    """Parsed PostgreSQL endpoint metadata with secret password redacted in repr/str."""

    host: str
    port: int
    user: str
    password: str
    database: str
    sslmode: str | None = None

    def __repr__(self) -> str:
        return (
            f"ParsedPgConnection(host={self.host!r}, port={self.port!r}, "
            f"user={self.user!r}, database={self.database!r}, sslmode={self.sslmode!r})"
        )

    def __str__(self) -> str:
        return repr(self)


@dataclass(frozen=True, slots=True)
class BackupManifest:
    """Checksum and schema metadata paired with a custom-format pg_dump file."""

    sha256: str
    alembic_revision: str
    database_name: str
    size_bytes: int
    created_at_utc: str
    row_counts: dict[str, int]


@dataclass(frozen=True, slots=True)
class RestoreVerificationReport:
    """Post-restore schema, Alembic revision, row-count, and financial invariant summary."""

    alembic_revision: str
    table_count: int
    row_counts: dict[str, int]
    orphan_payments: int
    negative_loyalty_balances: int
    passed: bool


def parse_asyncpg_url(database_url: str) -> ParsedPgConnection:
    """Parse an asyncpg/postgresql DSN cleanly without exposing credentials in logs."""
    cleaned = database_url.strip()
    if not cleaned:
        raise BackupRestoreError("DATABASE_URL is empty.")
    normalized = cleaned.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlsplit(normalized)
    if parsed.scheme != "postgresql" or not parsed.hostname:
        raise BackupRestoreError("Invalid PostgreSQL DATABASE_URL format.")
    db_name = parsed.path.lstrip("/")
    if not db_name:
        raise BackupRestoreError("DATABASE_URL is missing target database name.")
    query = parse_qs(parsed.query)
    ssl_candidates = query.get("sslmode") or query.get("ssl")
    sslmode = ssl_candidates[0] if ssl_candidates else None
    if sslmode == "true":
        sslmode = "require"
    return ParsedPgConnection(
        host=parsed.hostname,
        port=parsed.port or 5432,
        user=unquote(parsed.username or "postgres"),
        password=unquote(parsed.password or ""),
        database=unquote(db_name),
        sslmode=sslmode,
    )


def build_pg_subprocess_env(
    conn: ParsedPgConnection,
    *,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build subprocess environment with PGPASSWORD/PGSSLMODE without mutating caller state."""
    env = dict(base_env if base_env is not None else os.environ)
    if conn.password:
        env["PGPASSWORD"] = conn.password
    if conn.sslmode:
        env["PGSSLMODE"] = conn.sslmode
    return env


def _compute_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_path_for_dump(dump_path: Path) -> Path:
    """Return conventional sidecar manifest path `<dump_path>.manifest.json`."""
    return Path(f"{dump_path}.manifest.json")


def write_backup_manifest(
    *,
    dump_path: Path,
    alembic_revision: str,
    database_name: str,
    row_counts: dict[str, int],
) -> Path:
    """Compute SHA-256 of dump_path and write adjacent JSON manifest."""
    if not dump_path.is_file():
        raise BackupRestoreError(f"Backup dump file does not exist: {dump_path}")
    manifest = BackupManifest(
        sha256=_compute_file_sha256(dump_path),
        alembic_revision=alembic_revision,
        database_name=database_name,
        size_bytes=dump_path.stat().st_size,
        created_at_utc=datetime.now(UTC).isoformat(),
        row_counts=dict(row_counts),
    )
    out_path = manifest_path_for_dump(dump_path)
    out_path.write_text(json.dumps(asdict(manifest), indent=2, sort_keys=True), encoding="utf-8")
    return out_path


def verify_backup_manifest(
    *,
    dump_path: Path,
    manifest_path: Path | None = None,
) -> BackupManifest:
    """Verify backup dump exists, manifest is well-formed, and SHA-256 matches exactly."""
    if not dump_path.is_file():
        raise BackupRestoreError(f"Backup dump file not found: {dump_path}")
    resolved_manifest = manifest_path or manifest_path_for_dump(dump_path)
    if not resolved_manifest.is_file():
        raise BackupRestoreError(f"Backup manifest file not found: {resolved_manifest}")

    try:
        raw = json.loads(resolved_manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupRestoreError(f"Unable to read backup manifest: {resolved_manifest}") from exc

    required = ("sha256", "alembic_revision", "database_name", "size_bytes", "created_at_utc")
    for field in required:
        if field not in raw:
            raise BackupRestoreError(f"Backup manifest missing required field '{field}'.")

    actual_sha = _compute_file_sha256(dump_path)
    if actual_sha != raw["sha256"]:
        raise BackupRestoreError(
            "Backup dump checksum mismatch; aborting restore to prevent corrupt recovery."
        )
    actual_size = dump_path.stat().st_size
    if int(raw["size_bytes"]) != actual_size:
        raise BackupRestoreError(
            f"Backup dump size mismatch: expected {raw['size_bytes']}, got {actual_size}."
        )

    raw_counts = raw.get("row_counts") or {}
    if not isinstance(raw_counts, dict):
        raise BackupRestoreError("Backup manifest field 'row_counts' must be a mapping.")
    row_counts = {str(k): int(v) for k, v in raw_counts.items()}

    return BackupManifest(
        sha256=str(raw["sha256"]),
        alembic_revision=str(raw["alembic_revision"]),
        database_name=str(raw["database_name"]),
        size_bytes=actual_size,
        created_at_utc=str(raw["created_at_utc"]),
        row_counts=row_counts,
    )


async def _collect_db_snapshot_stats(database_url: str) -> tuple[str, dict[str, int]]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            rev = await conn.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))
            counts: dict[str, int] = {}
            for table in _CORE_INVARIANT_TABLES:
                exists = await conn.scalar(
                    text("SELECT to_regclass(:tname) IS NOT NULL"),
                    {"tname": f"public.{table}"},
                )
                if exists:
                    cnt = await conn.scalar(text(f'SELECT COUNT(*) FROM "{table}"'))
                    counts[table] = int(cnt or 0)
        return str(rev or ""), counts
    finally:
        await engine.dispose()


def _require_pg_binary(name: str) -> str:
    resolved = shutil.which(name)
    if resolved is None:
        raise BackupRestoreError(f"PostgreSQL client binary '{name}' was not found on PATH.")
    return resolved


def _run_subprocess(cmd: list[str], *, env: dict[str, str], label: str) -> None:
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = redact_sensitive_text((proc.stderr or proc.stdout or "").strip())[-500:]
        raise BackupRestoreError(f"{label} failed (exit {proc.returncode}): {err}")


async def run_pg_backup(*, database_url: str, output_path: Path) -> BackupManifest:
    """Create a custom-format PostgreSQL backup and adjacent SHA-256 manifest."""
    pg_dump_bin = _require_pg_binary("pg_dump")
    conn = parse_asyncpg_url(database_url)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        pg_dump_bin,
        "--format=custom",
        "--no-owner",
        "--no-acl",
        f"--host={conn.host}",
        f"--port={conn.port}",
        f"--username={conn.user}",
        f"--file={output_path}",
        conn.database,
    ]
    await asyncio.to_thread(
        _run_subprocess,
        cmd,
        env=build_pg_subprocess_env(conn),
        label="pg_dump",
    )
    revision, counts = await _collect_db_snapshot_stats(database_url)
    write_backup_manifest(
        dump_path=output_path,
        alembic_revision=revision,
        database_name=conn.database,
        row_counts=counts,
    )
    return verify_backup_manifest(dump_path=output_path)


async def run_pg_restore(
    *,
    target_database_url: str,
    dump_path: Path,
    manifest_path: Path | None = None,
    confirm_target_db: str,
) -> BackupManifest:
    """Verify checksum manifest and restore custom-format pg_dump into target database."""
    manifest = verify_backup_manifest(dump_path=dump_path, manifest_path=manifest_path)
    pg_restore_bin = _require_pg_binary("pg_restore")
    conn = parse_asyncpg_url(target_database_url)
    if confirm_target_db.strip() != conn.database:
        raise BackupRestoreError(
            "Target database confirmation mismatch; pass --confirm-target-db matching target DB."
        )

    cmd = [
        pg_restore_bin,
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-acl",
        "--single-transaction",
        f"--host={conn.host}",
        f"--port={conn.port}",
        f"--username={conn.user}",
        f"--dbname={conn.database}",
        str(dump_path),
    ]
    await asyncio.to_thread(
        _run_subprocess,
        cmd,
        env=build_pg_subprocess_env(conn),
        label="pg_restore",
    )
    return manifest


async def verify_restored_database_invariants(
    *,
    database_url: str,
    expected_alembic_revision: str,
    expected_row_counts: dict[str, int] | None = None,
) -> RestoreVerificationReport:
    """Validate Alembic version, public table count, row counts, and ledger invariants."""
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            rev = str(
                await conn.scalar(text("SELECT version_num FROM alembic_version LIMIT 1")) or ""
            )
            table_count = int(
                await conn.scalar(
                    text(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                    )
                )
                or 0
            )
            row_counts: dict[str, int] = {}
            for table in _CORE_INVARIANT_TABLES:
                cnt = await conn.scalar(text(f'SELECT COUNT(*) FROM "{table}"'))
                row_counts[table] = int(cnt or 0)

            orphan_payments = int(
                await conn.scalar(
                    text(
                        "SELECT COUNT(*) FROM payments p "
                        "LEFT JOIN orders o ON o.id = p.order_id "
                        "WHERE o.id IS NULL"
                    )
                )
                or 0
            )
            negative_balances = int(
                await conn.scalar(
                    text("SELECT COUNT(*) FROM loyalty_accounts WHERE points_balance < 0")
                )
                or 0
            )
    finally:
        await engine.dispose()

    if rev != expected_alembic_revision:
        raise BackupRestoreError(
            f"Restored DB revision mismatch: expected {expected_alembic_revision!r}, got {rev!r}."
        )
    if orphan_payments > 0:
        raise BackupRestoreError(f"Restored DB has {orphan_payments} orphan payment rows.")
    if negative_balances > 0:
        raise BackupRestoreError(
            f"Restored DB has {negative_balances} negative loyalty account balances."
        )
    if expected_row_counts is not None:
        for table, expected in expected_row_counts.items():
            if row_counts.get(table) != expected:
                raise BackupRestoreError(
                    f"Restored table '{table}' count mismatch: expected {expected}, got "
                    f"{row_counts.get(table)}."
                )

    return RestoreVerificationReport(
        alembic_revision=rev,
        table_count=table_count,
        row_counts=row_counts,
        orphan_payments=orphan_payments,
        negative_loyalty_balances=negative_balances,
        passed=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PostgreSQL backup and restore validation CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    backup_cmd = sub.add_parser("backup", help="Create pg_dump backup with SHA-256 manifest.")
    backup_cmd.add_argument("--output", required=True, type=Path)

    restore_cmd = sub.add_parser("restore", help="Verify manifest and restore pg_dump.")
    restore_cmd.add_argument("--dump", required=True, type=Path)
    restore_cmd.add_argument("--confirm-target-db", required=True)
    restore_cmd.add_argument("--target-url", default="")

    verify_cmd = sub.add_parser("verify-integrity", help="Verify restored DB invariants.")
    verify_cmd.add_argument("--expected-revision", required=True)
    verify_cmd.add_argument("--manifest", type=Path, default=None)
    verify_cmd.add_argument("--target-url", default="")

    args = parser.parse_args(argv)
    settings = get_settings()

    if args.command == "backup":
        manifest = asyncio.run(
            run_pg_backup(database_url=settings.database_url, output_path=args.output)
        )
        print(json.dumps({"status": "ok", "action": "backup", **asdict(manifest)}))
        return 0

    if args.command == "restore":
        target_url = args.target_url.strip() or settings.database_url
        manifest = asyncio.run(
            run_pg_restore(
                target_database_url=target_url,
                dump_path=args.dump,
                confirm_target_db=args.confirm_target_db,
            )
        )
        report = asyncio.run(
            verify_restored_database_invariants(
                database_url=target_url,
                expected_alembic_revision=manifest.alembic_revision,
                expected_row_counts=manifest.row_counts,
            )
        )
        print(json.dumps({"status": "ok", "action": "restore", **asdict(report)}))
        return 0

    expected_counts = None
    if args.manifest is not None:
        raw = json.loads(args.manifest.read_text(encoding="utf-8"))
        expected_counts = {str(k): int(v) for k, v in (raw.get("row_counts") or {}).items()}
    report = asyncio.run(
        verify_restored_database_invariants(
            database_url=args.target_url.strip() or settings.database_url,
            expected_alembic_revision=args.expected_revision,
            expected_row_counts=expected_counts,
        )
    )
    print(json.dumps({"status": "ok", "action": "verify-integrity", **asdict(report)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
