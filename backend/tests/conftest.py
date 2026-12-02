from collections.abc import AsyncIterator
from typing import Any

import pytest
from app.config import Settings
from app.main import create_app
from httpx import ASGITransport, AsyncClient


@pytest.fixture
def test_settings() -> Settings:
    """Return isolated test settings without requiring a live PostgreSQL server."""
    return Settings(
        app_name="grocery-commerce-test",
        app_env="test",
        app_debug=True,
        database_url="postgresql+asyncpg://grocery_user:grocery_test_password@localhost:5432/grocery_store_test",
    )


@pytest.fixture
async def api_client(test_settings: Settings) -> AsyncIterator[AsyncClient]:
    """Provide an HTTPX AsyncClient backed by the FastAPI app without triggering DB I/O."""
    app = create_app(settings=test_settings)

    class _FakeEngine:
        async def dispose(self) -> None:
            return None

    fake_engine: Any = _FakeEngine()
    app.state.db_engine = fake_engine

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
