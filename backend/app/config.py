from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables or a local .env file."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "grocery-commerce-api"
    app_env: Literal["local", "test", "staging", "production"] = "local"
    app_debug: bool = False
    database_url: str = (
        "postgresql+asyncpg://grocery_user:grocery_dev_password@localhost:5432/grocery_store"
    )

    @field_validator("database_url")
    @classmethod
    def validate_asyncpg_scheme(cls, value: str) -> str:
        """Enforce the asyncpg PostgreSQL driver scheme."""
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the 'postgresql+asyncpg://' scheme.")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
