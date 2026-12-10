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


@pytest.mark.unit
def test_staging_rejects_debug_and_explicit_dev_secrets() -> None:
    with pytest.raises(ValidationError, match="APP_DEBUG"):
        Settings(app_env="staging", app_debug=True)

    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            app_env="staging",
            jwt_secret_key="dev-insecure-jwt-secret-change-in-production-32chars",
        )

    with pytest.raises(ValidationError, match="OUTBOX_ENCRYPTION_KEY"):
        Settings(
            app_env="staging",
            outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        )


@pytest.mark.unit
def test_production_validate_integrations_requires_stripe_ses_alert_email_and_fcm_sa() -> None:
    base_kwargs: dict[str, object] = {
        "app_env": "production",
        "app_debug": False,
        "database_url": "postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        "db_ssl_required": True,
        "jwt_secret_key": "prod-only-cryptographically-random-secret-key-64bytes",
        "outbox_encryption_key": "prod-only-outbox-encryption-secret-key-64bytes",
        "media_storage_backend": "s3",
        "media_s3_bucket": "grocery-prod-media",
        "media_s3_region": "eu-west-1",
        "media_s3_access_key_id": "AKIA_MEDIA",
        "media_s3_secret_access_key": "media-secret-value-at-least-16",
        "metrics_auth_token": "prod-only-metrics-auth-token-at-least-32bytes",
    }
    incomplete = Settings(**base_kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="STRIPE_SECRET_KEY"):
        incomplete.validate_production_integrations()

    no_ses = Settings(
        **{
            **base_kwargs,
            "stripe_secret_key": "sk_live_test",
            "stripe_webhook_secret": "whsec_test",
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="ALLOW_DISABLED_EMAIL_IN_PRODUCTION"):
        no_ses.validate_production_integrations()

    intentionally_disabled_ses = Settings(
        **{
            **base_kwargs,
            "stripe_secret_key": "sk_live_test",
            "stripe_webhook_secret": "whsec_test",
            "allow_disabled_email_in_production": True,
        }  # type: ignore[arg-type]
    )
    intentionally_disabled_ses.validate_production_integrations()

    no_alert = Settings(
        **{
            **base_kwargs,
            "stripe_secret_key": "sk_live_test",
            "stripe_webhook_secret": "whsec_test",
            "ses_enabled": True,
            "ses_from_email": "ops@grocerystore.ie",
            "ses_access_key_id": "AKIA_TEST",
            "ses_secret_access_key": "secret_test",
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="RECONCILIATION_ALERT_EMAIL"):
        no_alert.validate_production_integrations()

    static_fcm = Settings(
        **{
            **base_kwargs,
            "stripe_secret_key": "sk_live_test",
            "stripe_webhook_secret": "whsec_test",
            "ses_enabled": True,
            "ses_from_email": "ops@grocerystore.ie",
            "ses_access_key_id": "AKIA_TEST",
            "ses_secret_access_key": "secret_test",
            "reconciliation_alert_email": "finance@grocerystore.ie",
            "fcm_enabled": True,
            "fcm_project_id": "grocery-prod",
            "fcm_access_token": "static-token",
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="FCM_SERVICE_ACCOUNT_JSON"):
        static_fcm.validate_production_integrations()

    ready = Settings(
        **{
            **base_kwargs,
            "stripe_secret_key": "sk_live_test",
            "stripe_webhook_secret": "whsec_test",
            "ses_enabled": True,
            "ses_from_email": "ops@grocerystore.ie",
            "ses_access_key_id": "AKIA_TEST",
            "ses_secret_access_key": "secret_test",
            "reconciliation_alert_email": "finance@grocerystore.ie",
            "fcm_enabled": True,
            "fcm_project_id": "grocery-prod",
            "fcm_service_account_json": '{"client_email":"sa@proj.iam","private_key":"k"}',
        }  # type: ignore[arg-type]
    )
    ready.validate_production_integrations()


@pytest.mark.unit
def test_create_app_hides_openapi_docs_in_production() -> None:
    prod_settings = Settings(
        app_env="production",
        app_debug=False,
        database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        jwt_secret_key="prod-only-cryptographically-random-secret-key-64bytes",
        outbox_encryption_key="prod-only-outbox-encryption-secret-key-64bytes",
    )
    prod_app = create_app(prod_settings)
    assert prod_app.docs_url is None
    assert prod_app.redoc_url is None
    assert prod_app.openapi_url is None


@pytest.mark.unit
def test_database_connection_budget_rejects_oversubscription() -> None:
    with pytest.raises(ValidationError, match="DB_POSTGRES_MAX_CONNECTIONS"):
        Settings(
            app_env="local",
            db_pool_size=15,
            db_max_overflow=15,
            db_expected_process_count=4,
            db_postgres_max_connections=100,
        )

    bounded = Settings(
        app_env="local",
        db_pool_size=5,
        db_max_overflow=10,
        db_expected_process_count=6,
        db_postgres_max_connections=100,
    )
    assert (
        bounded.db_pool_size + bounded.db_max_overflow
    ) * bounded.db_expected_process_count <= 100
