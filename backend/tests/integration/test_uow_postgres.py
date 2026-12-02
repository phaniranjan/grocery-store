from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.database import create_db_engine, create_session_factory
from app.core.uow import SqlAlchemyUnitOfWork
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession


class _TestRepoA:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert_item(self, table_name: str, key: str, value: int) -> None:
        await self._session.execute(
            text(f"INSERT INTO {table_name} (item_key, item_val) VALUES (:k, :v)"),
            {"k": key, "v": value},
        )


class _TestRepoB:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert_item(self, table_name: str, key: str, value: int) -> None:
        await self._session.execute(
            text(f"INSERT INTO {table_name} (item_key, item_val) VALUES (:k, :v)"),
            {"k": key, "v": value},
        )


@pytest.fixture
async def uow_test_table() -> AsyncIterator[tuple[str, SqlAlchemyUnitOfWork]]:
    """Create an isolated PostgreSQL table with a deferrable check constraint for UoW tests."""
    settings = Settings()
    engine = create_db_engine(settings)
    session_factory = create_session_factory(engine)
    table_name = f"_uow_test_{uuid4().hex[:12]}"

    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"""
                CREATE TABLE {table_name} (
                    id SERIAL PRIMARY KEY,
                    item_key VARCHAR(64) NOT NULL,
                    item_val INTEGER NOT NULL,
                    CONSTRAINT uq_{table_name}_key UNIQUE (item_key) DEFERRABLE INITIALLY DEFERRED
                )
                """
            )
        )

    try:
        yield table_name, SqlAlchemyUnitOfWork(session_factory)
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"DROP TABLE IF EXISTS {table_name}"))
        await engine.dispose()


async def _fetch_keys(uow_table: str) -> list[str]:
    settings = Settings()
    engine = create_db_engine(settings)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text(f"SELECT item_key FROM {uow_table} ORDER BY id"))
            return [str(row[0]) for row in rows.fetchall()]
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_uow_commits_two_repositories_atomically_in_postgres(
    uow_test_table: tuple[str, SqlAlchemyUnitOfWork],
) -> None:
    table_name, uow = uow_test_table

    async with uow:
        await _TestRepoA(uow.session).insert_item(table_name, "from-a", 10)
        await _TestRepoB(uow.session).insert_item(table_name, "from-b", 20)
        await uow.commit()

    assert await _fetch_keys(table_name) == ["from-a", "from-b"]


@pytest.mark.integration
async def test_uow_rolls_back_both_repositories_on_exception_in_postgres(
    uow_test_table: tuple[str, SqlAlchemyUnitOfWork],
) -> None:
    table_name, uow = uow_test_table

    with pytest.raises(RuntimeError, match="abort"):
        async with uow:
            await _TestRepoA(uow.session).insert_item(table_name, "from-a", 10)
            await _TestRepoB(uow.session).insert_item(table_name, "from-b", 20)
            raise RuntimeError("abort")

    assert await _fetch_keys(table_name) == []


@pytest.mark.integration
async def test_uow_rolls_back_uncommitted_work_on_exit_in_postgres(
    uow_test_table: tuple[str, SqlAlchemyUnitOfWork],
) -> None:
    table_name, uow = uow_test_table

    async with uow:
        await _TestRepoA(uow.session).insert_item(table_name, "uncommitted-a", 10)
        await _TestRepoB(uow.session).insert_item(table_name, "uncommitted-b", 20)

    assert await _fetch_keys(table_name) == []


@pytest.mark.integration
async def test_uow_commit_failure_rolls_back_and_closes_session_in_postgres(
    uow_test_table: tuple[str, SqlAlchemyUnitOfWork],
) -> None:
    table_name, uow = uow_test_table
    captured_session: AsyncSession | None = None

    with pytest.raises(IntegrityError):
        async with uow:
            captured_session = uow.session
            await _TestRepoA(uow.session).insert_item(table_name, "dup-key", 10)
            await _TestRepoB(uow.session).insert_item(table_name, "dup-key", 20)
            await uow.commit()

    assert captured_session is not None
    assert captured_session.in_transaction() is False
    assert await _fetch_keys(table_name) == []


@pytest.mark.integration
async def test_uow_and_session_cannot_be_reused_after_completion_in_postgres(
    uow_test_table: tuple[str, SqlAlchemyUnitOfWork],
) -> None:
    table_name, uow = uow_test_table
    captured_session: AsyncSession | None = None

    async with uow:
        captured_session = uow.session
        await _TestRepoA(uow.session).insert_item(table_name, "once", 1)
        await uow.commit()
        with pytest.raises(RuntimeError, match="already"):
            _ = uow.session

    assert captured_session is not None
    assert captured_session.in_transaction() is False

    with pytest.raises(RuntimeError, match="active UnitOfWork context"):
        _ = uow.session

    with pytest.raises(RuntimeError, match="reused"):
        async with uow:
            pass


@pytest.mark.integration
async def test_uow_explicit_rollback_is_terminal_in_postgres(
    uow_test_table: tuple[str, SqlAlchemyUnitOfWork],
) -> None:
    table_name, uow = uow_test_table
    captured_session: AsyncSession | None = None

    async with uow:
        captured_session = uow.session
        await _TestRepoA(uow.session).insert_item(table_name, "rolled-back", 42)
        await uow.rollback()

        with pytest.raises(RuntimeError, match="rolled back"):
            _ = uow.session

        with pytest.raises(RuntimeError, match="rolled back"):
            await uow.commit()

        with pytest.raises(RuntimeError, match="rolled back"):
            await uow.rollback()

    assert captured_session is not None
    assert captured_session.in_transaction() is False
    assert await _fetch_keys(table_name) == []

    with pytest.raises(RuntimeError, match="reused"):
        async with uow:
            pass

    fresh_uow = SqlAlchemyUnitOfWork(uow._session_factory)
    async with fresh_uow:
        await _TestRepoB(fresh_uow.session).insert_item(table_name, "fresh-tx", 99)
        await fresh_uow.commit()

    assert await _fetch_keys(table_name) == ["fresh-tx"]
