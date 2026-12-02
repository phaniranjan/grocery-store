import logging
from contextlib import asynccontextmanager
from typing import Any

import pytest
from app.config import Settings
from app.main import create_app
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine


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
        raise ConnectionRefusedError(
            "Cannot connect to postgresql+asyncpg://grocery_user:secret@localhost:5432/db"
        )
        yield  # pragma: no cover

    async def dispose(self) -> None:
        return None


class _ToggleableEngine:
    def __init__(self, *, healthy: bool) -> None:
        self.healthy = healthy
        self.connection = _HealthyConnection()

    @asynccontextmanager
    async def connect(self) -> Any:
        if not self.healthy:
            raise ConnectionRefusedError("PostgreSQL temporarily unavailable")
        yield self.connection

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
async def test_health_ready_returns_503_and_logs_without_exposing_secrets(
    test_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(settings=test_settings)
    app.state.db_engine = _UnhealthyEngine()

    with caplog.at_level(logging.ERROR, logger="app.core.database"):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json() == {"status": "unready", "database": "unavailable"}
    assert "secret" not in response.text
    assert "grocery_user" not in response.text
    assert "ConnectionRefusedError" not in response.text
    assert "Database readiness check failed" in caplog.text


@pytest.mark.api
async def test_health_ready_recovers_from_503_to_200(test_settings: Settings) -> None:
    app = create_app(settings=test_settings)
    toggle_engine = _ToggleableEngine(healthy=False)
    app.state.db_engine = toggle_engine

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        unready_response = await client.get("/health/ready")
        assert unready_response.status_code == 503
        assert unready_response.json() == {"status": "unready", "database": "unavailable"}

        toggle_engine.healthy = True
        ready_response = await client.get("/health/ready")
        assert ready_response.status_code == 200
        assert ready_response.json() == {"status": "ready", "database": "ok"}


@pytest.mark.api
async def test_lifespan_initializes_and_disposes_async_engine(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(settings=test_settings)
    disposed = False
    original_dispose = AsyncEngine.dispose

    async def _spy_dispose(self: AsyncEngine, close: bool = True) -> None:
        nonlocal disposed
        await original_dispose(self, close=close)
        disposed = True

    monkeypatch.setattr(AsyncEngine, "dispose", _spy_dispose)

    async with app.router.lifespan_context(app):
        engine = app.state.db_engine
        assert engine is not None
        assert app.state.session_factory is not None
        assert str(engine.url).startswith("postgresql+asyncpg://")
        assert disposed is False

    assert disposed is True
