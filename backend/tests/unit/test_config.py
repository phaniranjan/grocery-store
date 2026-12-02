import pytest
from app.config import Settings
from pydantic import ValidationError


@pytest.mark.unit
def test_settings_accepts_valid_asyncpg_url() -> None:
    settings = Settings(
        app_env="local",
        database_url="postgresql+asyncpg://user:pass@localhost:5432/grocery_store",
    )

    assert settings.app_env == "local"
    assert settings.database_url.startswith("postgresql+asyncpg://")


@pytest.mark.unit
def test_settings_rejects_non_asyncpg_database_url() -> None:
    with pytest.raises(ValidationError):
        Settings(database_url="sqlite:///./local.db")


@pytest.mark.unit
def test_settings_rejects_invalid_app_env() -> None:
    with pytest.raises(ValidationError):
        Settings(
            app_env="invalid-env",  # type: ignore[arg-type]
            database_url="postgresql+asyncpg://user:pass@localhost:5432/grocery_store",
        )
