"""Serialize Alembic schema migrations under a PostgreSQL session advisory lock.

Prevents concurrent container replicas from racing on `alembic upgrade head`, and
supports `--check` mode for pre-traffic readiness validation (`current == head`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.config import Settings, get_settings
from app.core.database import create_db_engine
from app.core.logging import configure_logging, redact_sensitive_text
from sqlalchemy import text

MIGRATION_ADVISORY_LOCK_ID = 391203
BACKEND_ROOT = Path(__file__).resolve().parents[1]


def get_code_head_revision() -> str:
    """Return the single expected Alembic head revision from repository scripts."""
    cfg = Config(str(BACKEND_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    script_dir = ScriptDirectory.from_config(cfg)
    heads = script_dir.get_heads()
    if len(heads) != 1:
        raise RuntimeError(f"Expected single Alembic head revision, found: {heads}")
    return str(heads[0])


def _run_alembic_upgrade(database_url: str) -> None:
    alembic_exe = Path(sys.executable).with_name("alembic")
    cmd = (
        [str(alembic_exe), "upgrade", "head"]
        if alembic_exe.exists()
        else [sys.executable, "-m", "alembic", "upgrade", "head"]
    )
    env = dict(os.environ)
    env["DATABASE_URL"] = database_url
    proc = subprocess.run(
        cmd,
        cwd=BACKEND_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err_snippet = redact_sensitive_text((proc.stderr or proc.stdout or "").strip())[-500:]
        raise RuntimeError(f"Alembic upgrade failed (code {proc.returncode}): {err_snippet}")


async def acquire_lock_and_migrate(
    *,
    check_only: bool = False,
    settings: Settings | None = None,
) -> str:
    """Upgrade to Alembic head behind a PostgreSQL advisory lock, or verify current == head."""
    resolved = settings or get_settings()
    expected_head = get_code_head_revision()
    engine = create_db_engine(resolved)

    try:
        if check_only:
            async with engine.connect() as conn:
                current = await conn.scalar(text("SELECT version_num FROM alembic_version LIMIT 1"))
            if str(current or "") != expected_head:
                raise RuntimeError(
                    "Database schema revision mismatch: "
                    f"current={current!r}, head={expected_head!r}."
                )
            return str(current)

        async with engine.connect() as lock_conn:
            autocommit_conn = await lock_conn.execution_options(isolation_level="AUTOCOMMIT")
            await autocommit_conn.execute(
                text("SELECT pg_advisory_lock(:lock_id)"),
                {"lock_id": MIGRATION_ADVISORY_LOCK_ID},
            )
            try:
                await asyncio.to_thread(_run_alembic_upgrade, resolved.database_url)
                current_after = await autocommit_conn.scalar(
                    text("SELECT version_num FROM alembic_version LIMIT 1")
                )
            finally:
                await autocommit_conn.execute(
                    text("SELECT pg_advisory_unlock(:lock_id)"),
                    {"lock_id": MIGRATION_ADVISORY_LOCK_ID},
                )

        if str(current_after or "") != expected_head:
            raise RuntimeError(
                "Post-migration revision mismatch: "
                f"current={current_after!r}, head={expected_head!r}."
            )
        return str(current_after)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Advisory-locked Alembic migration runner.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify current database revision matches repository head without migrating.",
    )
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(
        settings.log_level,
        service_name=f"{settings.app_name}-migrate",
        environment=settings.app_env,
    )
    revision = asyncio.run(acquire_lock_and_migrate(check_only=args.check, settings=settings))
    print(
        json.dumps(
            {
                "status": "ok",
                "mode": "check" if args.check else "upgrade",
                "revision": revision,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
