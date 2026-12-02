import pytest
from app.config import Settings
from app.db import create_db_engine
from sqlalchemy import text


@pytest.mark.integration
async def test_postgres_16_connectivity() -> None:
    settings = Settings()
    engine = create_db_engine(settings)

    try:
        async with engine.connect() as conn:
            ping = await conn.scalar(text("SELECT 1"))
            version_num = await conn.scalar(
                text("SELECT current_setting('server_version_num')::int")
            )
    finally:
        await engine.dispose()

    assert ping == 1
    assert version_num is not None
    assert 160000 <= version_num < 170000
