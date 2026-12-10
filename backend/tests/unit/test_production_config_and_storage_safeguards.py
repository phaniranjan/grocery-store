from datetime import datetime
from unittest.mock import patch

import pytest
from app.config import Settings
from app.main import create_app
from app.modules.catalogue.enrichment.dependencies import build_catalogue_enrichment_service
from app.modules.catalogue.storage import LocalMediaStorageProvider, S3MediaStorageProvider
from app.modules.catalogue.storage_factory import build_media_storage_provider
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import ValidationError

pytestmark = pytest.mark.unit

_VALID_PROD_KWARGS: dict[str, object] = {
    "app_env": "production",
    "app_debug": False,
    "database_url": "postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
    "db_ssl_required": True,
    "jwt_secret_key": "prod-only-cryptographically-random-secret-key-64bytes",
    "outbox_encryption_key": "prod-only-outbox-encryption-secret-key-64bytes",
    "stripe_secret_key": "sk_live_test",
    "stripe_webhook_secret": "whsec_test",
    "ses_enabled": True,
    "ses_from_email": "ops@grocerystore.ie",
    "ses_access_key_id": "AKIA_TEST",
    "ses_secret_access_key": "secret_test",
    "reconciliation_alert_email": "finance@grocerystore.ie",
    "media_storage_backend": "s3",
    "media_s3_bucket": "grocery-prod-media",
    "media_s3_region": "eu-west-1",
    "media_s3_access_key_id": "AKIA_MEDIA",
    "media_s3_secret_access_key": "media-secret-value-at-least-16",
    "metrics_auth_token": "prod-only-metrics-auth-token-at-least-32bytes",
}


def test_storage_factory_selects_local_for_dev_and_s3_for_persistent_modes() -> None:
    local_settings = Settings(app_env="local", media_storage_backend="local")
    local_provider = build_media_storage_provider(local_settings)
    assert isinstance(local_provider, LocalMediaStorageProvider)

    test_settings = Settings(app_env="test", media_storage_backend="local")
    assert isinstance(build_media_storage_provider(test_settings), LocalMediaStorageProvider)

    prod_settings = Settings(**_VALID_PROD_KWARGS)  # type: ignore[arg-type]
    s3_provider = build_media_storage_provider(prod_settings)
    assert isinstance(s3_provider, S3MediaStorageProvider)
    prod_settings.validate_production_integrations()


def test_staging_and_production_reject_local_ephemeral_storage_at_startup() -> None:
    staging_local = Settings(app_env="staging", media_storage_backend="local")
    with pytest.raises(ValueError, match="Persistent media storage"):
        staging_local.validate_production_integrations()

    prod_local_kwargs = {
        k: v for k, v in _VALID_PROD_KWARGS.items() if not str(k).startswith("media_")
    }
    prod_local = Settings(**prod_local_kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Persistent media storage"):
        prod_local.validate_production_integrations()


def test_s3_storage_configuration_validation_rejects_missing_or_invalid_values() -> None:
    with pytest.raises(ValidationError, match=r"MEDIA_S3_BUCKET|bucket"):
        Settings(app_env="local", media_storage_backend="s3", media_s3_bucket="")

    with pytest.raises(ValidationError, match=r"MEDIA_S3_ACCESS_KEY_ID|access_key_id"):
        Settings(
            app_env="local",
            media_storage_backend="s3",
            media_s3_bucket="valid-bucket",
            media_s3_region="eu-west-1",
            media_s3_access_key_id="",
            media_s3_secret_access_key="secret",
        )

    with pytest.raises(ValidationError, match=r"prefix|INVALID_MEDIA_KEY_PREFIX"):
        Settings(
            app_env="local",
            media_storage_backend="s3",
            media_s3_bucket="valid-bucket",
            media_s3_region="eu-west-1",
            media_s3_access_key_id="AKIA_TEST",
            media_s3_secret_access_key="secret",
            media_s3_key_prefix="../outside",
        )

    prod_insecure_cdn = Settings(
        **{
            **_VALID_PROD_KWARGS,
            "media_s3_public_base_url": "http://cdn.grocerystore.ie",
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="HTTPS"):
        prod_insecure_cdn.validate_production_integrations()

    prod_loopback_endpoint = Settings(
        **{
            **_VALID_PROD_KWARGS,
            "media_s3_endpoint_url": "https://127.0.0.1:9000",
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match=r"localhost|loopback"):
        prod_loopback_endpoint.validate_production_integrations()

    # Finding 1: HTTP S3 endpoints allowed locally for MinIO, rejected in staging and production
    local_minio = Settings(
        app_env="local",
        media_storage_backend="s3",
        media_s3_bucket="grocery-local-media",
        media_s3_region="eu-west-1",
        media_s3_access_key_id="minio_user",
        media_s3_secret_access_key="minio_password",
        media_s3_endpoint_url="http://127.0.0.1:9000",
    )
    assert isinstance(build_media_storage_provider(local_minio), S3MediaStorageProvider)

    with pytest.raises(ValidationError, match=r"MEDIA_S3_ENDPOINT_URL.*HTTPS"):
        Settings(
            app_env="staging",
            media_storage_backend="s3",
            media_s3_bucket="grocery-staging-media",
            media_s3_region="eu-west-1",
            media_s3_access_key_id="AKIA_STAGE",
            media_s3_secret_access_key="stage-secret-value",
            media_s3_endpoint_url="http://minio.staging.internal:9000",
        )

    with pytest.raises(ValidationError, match=r"MEDIA_S3_ENDPOINT_URL.*HTTPS"):
        Settings(**{**_VALID_PROD_KWARGS, "media_s3_endpoint_url": "http://s3.eu-west-1.internal"})  # type: ignore[arg-type]

    staging_https = Settings(
        app_env="staging",
        media_storage_backend="s3",
        media_s3_bucket="grocery-staging-media",
        media_s3_region="eu-west-1",
        media_s3_access_key_id="AKIA_STAGE",
        media_s3_secret_access_key="stage-secret-value",
        media_s3_endpoint_url="https://s3.staging.example.com",
        metrics_auth_token="staging-metrics-auth-token-at-least-32",
    )
    staging_https.validate_production_integrations()

    prod_https = Settings(
        **{
            **_VALID_PROD_KWARGS,
            "media_s3_endpoint_url": "https://s3.eu-west-1.example.com",
        }  # type: ignore[arg-type]
    )
    prod_https.validate_production_integrations()

    # Omitting optional custom endpoint remains valid for native AWS S3
    Settings(**_VALID_PROD_KWARGS).validate_production_integrations()  # type: ignore[arg-type]


def test_production_and_enrichment_reject_insufficient_storage_capabilities() -> None:
    with pytest.raises(ValueError, match="lifecycle cleanup"):
        Settings(
            **{
                **_VALID_PROD_KWARGS,
                "media_s3_lifecycle_cleanup_supported": False,
                "catalogue_enrichment_allow_external_images": True,
            }  # type: ignore[arg-type]
        )

    no_cleanup_prod = Settings(
        **{
            **_VALID_PROD_KWARGS,
            "media_s3_lifecycle_cleanup_supported": False,
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match="lifecycle"):
        no_cleanup_prod.validate_production_integrations()

    # Even if constructed with local storage in staging for non-lifespan code paths,
    # enabling external enrichment image ingestion must fail closed.
    with pytest.raises(ValidationError, match=r"Persistent media storage|external image"):
        Settings(
            app_env="staging",
            media_storage_backend="local",
            catalogue_enrichment_allow_external_images=True,
        )

    class _ProviderWithoutCleanup:
        provider_name = "broken"
        is_persistent = True
        supports_lifecycle_cleanup = False

        def build_public_url(self, storage_key: str) -> str:
            return storage_key

        async def list_objects_older_than(self, *, cutoff: datetime, limit: int = 500) -> list[str]:
            _ = (cutoff, limit)
            return []

    fake_session_factory = object()
    assert isinstance(fake_session_factory, object)
    with patch(
        "app.modules.catalogue.enrichment.dependencies.build_media_storage_provider",
        return_value=_ProviderWithoutCleanup(),
    ):
        enabled_local = Settings(
            app_env="local",
            catalogue_enrichment_allow_external_images=True,
        )
        with pytest.raises(ValueError, match="lifecycle cleanup"):
            build_catalogue_enrichment_service(
                session_factory=fake_session_factory,  # type: ignore[arg-type]
                settings=enabled_local,
            )


def test_production_network_cors_trusted_hosts_proxy_and_db_ssl_validation() -> None:
    with pytest.raises(ValidationError, match="TRUSTED_PROXY_IPS"):
        Settings(app_env="local", trusted_proxy_ips="10.0.0.0/24,not-a-cidr")

    with pytest.raises(ValidationError, match="CORS_ALLOWED_ORIGINS"):
        Settings(app_env="staging", cors_allowed_origins="*")

    with pytest.raises(ValidationError, match="HTTPS"):
        Settings(**{**_VALID_PROD_KWARGS, "cors_allowed_origins": "http://shop.grocerystore.ie"})  # type: ignore[arg-type]

    for bad_trusted_host in ("*", "*.example.com", "api.*.example.com"):
        with pytest.raises(ValidationError, match="TRUSTED_HOSTS") as prod_exc:
            Settings(**{**_VALID_PROD_KWARGS, "trusted_hosts": bad_trusted_host})  # type: ignore[arg-type]
        assert "media-secret-value-at-least-16" not in str(prod_exc.value)

        with pytest.raises(ValidationError, match="TRUSTED_HOSTS"):
            Settings(app_env="staging", trusted_hosts=bad_trusted_host)

    # Local development continues permitting explicit TRUSTED_HOSTS behavior when needed
    local_hosts = Settings(app_env="local", trusted_hosts="*,localhost")
    assert local_hosts.parse_trusted_hosts() == ["*", "localhost"]

    valid_prod_hosts_kwargs = {
        **_VALID_PROD_KWARGS,
        "trusted_hosts": "api.grocerystore.ie,shop.grocerystore.ie",
    }
    valid_hosts = Settings(**valid_prod_hosts_kwargs)  # type: ignore[arg-type]
    assert valid_hosts.parse_trusted_hosts() == ["api.grocerystore.ie", "shop.grocerystore.ie"]

    no_ssl_prod = Settings(**{**_VALID_PROD_KWARGS, "db_ssl_required": False})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="DB_SSL_REQUIRED"):
        no_ssl_prod.validate_production_integrations()

    explicit_no_ssl_prod = Settings(
        **{
            **_VALID_PROD_KWARGS,
            "db_ssl_required": False,
            "allow_unencrypted_db_in_production": True,
        }  # type: ignore[arg-type]
    )
    explicit_no_ssl_prod.validate_production_integrations()

    valid_net_app = create_app(
        Settings(
            **{
                **_VALID_PROD_KWARGS,
                "cors_allowed_origins": "https://shop.grocerystore.ie,https://admin.grocerystore.ie",
                "trusted_hosts": "api.grocerystore.ie",
                "trusted_proxy_ips": "10.0.0.0/16,172.16.0.10",
            }  # type: ignore[arg-type]
        )
    )
    middleware_classes: set[object] = {m.cls for m in valid_net_app.user_middleware}
    assert CORSMiddleware in middleware_classes
    assert TrustedHostMiddleware in middleware_classes
    assert isinstance(valid_net_app.state.media_storage, S3MediaStorageProvider)


def test_secrets_are_not_leaked_in_settings_repr_or_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = Settings(**_VALID_PROD_KWARGS)  # type: ignore[arg-type]
    with caplog.at_level("DEBUG"):
        provider = build_media_storage_provider(settings)
        settings.validate_production_integrations()

    secret_val = "media-secret-value-at-least-16"
    assert secret_val not in repr(provider)
    for rec in caplog.records:
        assert secret_val not in rec.getMessage()


def test_production_rejects_stripe_test_keys_and_invalid_webhook_secret() -> None:
    test_secret_prod = Settings(
        **{
            **_VALID_PROD_KWARGS,
            "stripe_secret_key": "sk_test_51abc",
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match=r"STRIPE_SECRET_KEY|test key"):
        test_secret_prod.validate_production_integrations()

    test_pub_prod = Settings(
        **{
            **_VALID_PROD_KWARGS,
            "stripe_publishable_key": "pk_test_51abc",
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match=r"STRIPE_PUBLISHABLE_KEY|test key"):
        test_pub_prod.validate_production_integrations()

    bad_wh_prod = Settings(
        **{
            **_VALID_PROD_KWARGS,
            "stripe_webhook_secret": "not-a-whsec-secret",
        }  # type: ignore[arg-type]
    )
    with pytest.raises(ValueError, match=r"STRIPE_WEBHOOK_SECRET|whsec_"):
        bad_wh_prod.validate_production_integrations()

    # Staging permits Stripe test keys safely while rejecting APP_DEBUG=true
    with pytest.raises(ValidationError, match="APP_DEBUG"):
        Settings(app_env="staging", app_debug=True)
    staging_ok = Settings(
        app_env="staging",
        app_debug=False,
        media_storage_backend="s3",
        media_s3_bucket="grocery-staging-media",
        media_s3_region="eu-west-1",
        media_s3_access_key_id="AKIA_STAGING",
        media_s3_secret_access_key="staging-secret-16chars",
        metrics_auth_token="staging-metrics-auth-token-at-least-32",
        stripe_secret_key="sk_test_staging_123",
        stripe_webhook_secret="whsec_staging_123",
    )
    staging_ok.validate_production_integrations()


def test_container_and_staging_compose_deployment_hardening() -> None:
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[3]
    backend_dockerfile = (repo_root / "backend" / "Dockerfile").read_text(encoding="utf-8")
    web_dockerfile = (repo_root / "web" / "Dockerfile").read_text(encoding="utf-8")
    base_compose = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")
    staging_compose = (repo_root / "docker-compose.staging.yml").read_text(encoding="utf-8")

    # Docker images must drop root privileges
    assert "USER appuser" in backend_dockerfile
    assert "USER node" in web_dockerfile

    # Base compose worker stop_grace_period must exceed 25s default WORKER_SHUTDOWN_GRACE_SECONDS
    assert "stop_grace_period: 35s" in base_compose

    # Staging compose must run migrations in dedicated one-shot step before backend/worker
    assert "migrate:" in staging_compose
    assert "scripts.migrate_with_lock" in staging_compose
    assert "service_completed_successfully" in staging_compose
    assert "APP_ENV: staging" in staging_compose
    assert "NODE_ENV: production" in staging_compose
    assert "--proxy-headers" in staging_compose
