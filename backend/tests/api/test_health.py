from contextlib import asynccontextmanager
from typing import Any

import pytest
from app.config import Settings
from app.main import create_app
from httpx import ASGITransport, AsyncClient


class _HealthyConnection:
    def __init__(self) -> None:
        self.executed_queries: list[str] = []

    async def execute(self, statement: Any) -> int:
        self.executed_queries.append(str(statement))
        return 1


class _HealthyEngine:
    def __init__(self) -> None:
        self.connection = _HealthyConnection()
        self.disposed = False

    @asynccontextmanager
    async def connect(self) -> Any:
        yield self.connection

    async def dispose(self) -> None:
        self.disposed = True


class _UnhealthyEngine:
    @asynccontextmanager
    async def connect(self) -> Any:
        raise ConnectionRefusedError("PostgreSQL unavailable")
        yield  # pragma: no cover

    async def dispose(self) -> None:
        return None


@pytest.mark.api
async def test_health_live_succeeds_without_database(test_settings: Settings) -> None:
    app = create_app(settings=test_settings)
    app.state.db_engine = _UnhealthyEngine()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.api
async def test_health_ready_executes_select_1_and_returns_200(test_settings: Settings) -> None:
    app = create_app(settings=test_settings)
    healthy_engine = _HealthyEngine()
    app.state.db_engine = healthy_engine

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}
    assert healthy_engine.connection.executed_queries == ["SELECT 1"]


@pytest.mark.api
async def test_health_ready_returns_503_when_postgres_unavailable(test_settings: Settings) -> None:
    app = create_app(settings=test_settings)
    app.state.db_engine = _UnhealthyEngine()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unready", "database": "unavailable"}


@pytest.mark.api
async def test_lifespan_initializes_and_disposes_async_engine(test_settings: Settings) -> None:
    app = create_app(settings=test_settings)

    async with app.router.lifespan_context(app):
        engine = app.state.db_engine
        assert engine is not None
        assert str(engine.url).startswith("postgresql+asyncpg://")
