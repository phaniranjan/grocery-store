from pathlib import Path

import pytest
from app.config import Settings, get_settings
from app.main import create_app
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


@pytest.mark.unit
def test_production_rejects_app_debug_true() -> None:
    with pytest.raises(ValidationError, match="APP_DEBUG must be false"):
        Settings(
            app_env="production",
            app_debug=True,
            database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        )


@pytest.mark.unit
def test_production_requires_explicit_database_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValidationError, match="DATABASE_URL must be explicitly provided"):
        Settings(app_env="production", app_debug=False)


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_url",
    [
        "postgresql+asyncpg://grocery_user:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        "postgresql+asyncpg://prod_api:grocery_dev_password@rds.eu-west-1.internal:5432/grocery_prod",
        "postgresql+asyncpg://prod_api:grocery_test_password@rds.eu-west-1.internal:5432/grocery_prod",
        "postgresql+asyncpg://prod_api:StrongProdSecret99@localhost:5432/grocery_prod",
        "postgresql+asyncpg://prod_api@rds.eu-west-1.internal:5432/grocery_prod",
    ],
)
def test_production_rejects_dev_credentials_and_defaults(bad_url: str) -> None:
    with pytest.raises(ValidationError, match="Development database credentials"):
        Settings(
            app_env="production",
            app_debug=False,
            database_url=bad_url,
        )


@pytest.mark.unit
def test_production_accepts_explicit_non_dev_configuration() -> None:
    settings = Settings(
        app_env="production",
        app_debug=False,
        database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        jwt_secret_key="prod-only-cryptographically-random-secret-key-64bytes",
        outbox_encryption_key="prod-only-outbox-encryption-secret-key-64bytes",
    )

    assert settings.app_env == "production"
    assert settings.app_debug is False


@pytest.mark.unit
def test_production_requires_explicit_non_default_outbox_encryption_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OUTBOX_ENCRYPTION_KEY", raising=False)

    with pytest.raises(ValidationError, match="OUTBOX_ENCRYPTION_KEY"):
        Settings(
            app_env="production",
            app_debug=False,
            database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
            jwt_secret_key="prod-only-cryptographically-random-secret-key-64bytes",
        )

    with pytest.raises(ValidationError, match="OUTBOX_ENCRYPTION_KEY"):
        Settings(
            app_env="production",
            app_debug=False,
            database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
            jwt_secret_key="prod-only-cryptographically-random-secret-key-64bytes",
            outbox_encryption_key="too-short",
        )


@pytest.mark.unit
def test_production_requires_explicit_non_default_jwt_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)

    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            app_env="production",
            app_debug=False,
            database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        )

    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            app_env="production",
            app_debug=False,
            database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
            jwt_secret_key="too-short",
        )


@pytest.mark.unit
def test_startup_fails_on_invalid_production_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("APP_DEBUG", "true")
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
    )
    get_settings.cache_clear()

    try:
        with pytest.raises(ValidationError):
            create_app()
    finally:
        get_settings.cache_clear()
