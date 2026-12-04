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


@pytest.mark.unit
@pytest.mark.parametrize("bad_env", ["test", "staging", "production"])
def test_local_payment_simulation_rejected_outside_local_app_env(
    bad_env: str,
) -> None:
    kwargs: dict[str, object] = {
        "app_env": bad_env,
        "enable_local_payment_simulation": True,
    }
    if bad_env == "production":
        kwargs.update(
            {
                "app_debug": False,
                "database_url": "postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
                "jwt_secret_key": "prod-only-cryptographically-random-secret-key-64bytes",
                "outbox_encryption_key": "prod-only-outbox-encryption-secret-key-64bytes",
            }
        )
    with pytest.raises(ValidationError, match="ENABLE_LOCAL_PAYMENT_SIMULATION"):
        Settings(**kwargs)  # type: ignore[arg-type]


@pytest.mark.unit
def test_local_payment_simulation_rejected_when_stripe_secret_key_configured() -> None:
    with pytest.raises(ValidationError, match="STRIPE_SECRET_KEY"):
        Settings(
            app_env="local",
            enable_local_payment_simulation=True,
            stripe_secret_key="sk_test_123",
        )


@pytest.mark.unit
def test_gateway_selection_separates_explicit_local_simulation_from_staging_and_prod() -> None:
    from app.core.exceptions import ExternalServiceUnavailableError
    from app.modules.checkout.dependencies import build_payment_gateway
    from app.modules.checkout.gateway import (
        DeferredPaymentGateway,
        LocalSimulatedPaymentGateway,
        StripeHttpPaymentGateway,
    )

    local_default = Settings(app_env="local", enable_local_payment_simulation=False)
    gw_default = build_payment_gateway(local_default)
    assert isinstance(gw_default, DeferredPaymentGateway)
    assert not isinstance(gw_default, LocalSimulatedPaymentGateway)

    local_sim = Settings(app_env="local", enable_local_payment_simulation=True)
    gw_sim = build_payment_gateway(local_sim)
    assert isinstance(gw_sim, LocalSimulatedPaymentGateway)

    local_stripe = Settings(app_env="local", stripe_secret_key="sk_test_123")
    assert isinstance(build_payment_gateway(local_stripe), StripeHttpPaymentGateway)

    staging_missing = Settings(app_env="staging")
    staging_gw = build_payment_gateway(staging_missing)
    assert not isinstance(staging_gw, LocalSimulatedPaymentGateway)
    assert staging_gw.__class__.__name__ != "LocalSimulatedPaymentGateway"
    with pytest.raises(ExternalServiceUnavailableError, match="not configured"):
        import asyncio
        from decimal import Decimal
        from uuid import uuid4

        asyncio.run(
            staging_gw.initiate_payment(
                order_id=uuid4(),
                order_number="ORD-1",
                amount_eur=Decimal("10.00"),
                amount_cents=1000,
                currency="EUR",
                idempotency_key="pi_create_1",
            )
        )
