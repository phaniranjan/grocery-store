import ipaddress
import re
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_USERNAMES = frozenset({"grocery_user", "postgres"})
_DEV_PASSWORDS = frozenset(
    {"", "grocery_dev_password", "grocery_test_password", "password", "postgres"}
)
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_DEV_JWT_SECRET = "dev-insecure-jwt-secret-change-in-production-32chars"
_MIN_PROD_JWT_SECRET_LENGTH = 32
_DEV_OUTBOX_ENCRYPTION_KEY = "dev-insecure-outbox-key-change-in-production-32"
_MIN_PROD_OUTBOX_KEY_LENGTH = 32
_S3_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_S3_REGION_RE = re.compile(r"^[a-z0-9-]{2,32}$")
_S3_KEY_PREFIX_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")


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
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    database_url: str = (
        "postgresql+asyncpg://grocery_user:grocery_dev_password@localhost:5432/grocery_store"
    )
    jwt_secret_key: str = _DEV_JWT_SECRET
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 30
    outbox_encryption_key: str = _DEV_OUTBOX_ENCRYPTION_KEY
    password_reset_token_expire_minutes: int = 30
    password_reset_rate_limit_requests: int = 5
    password_reset_rate_limit_window_seconds: int = 900
    login_rate_limit_requests: int = 10
    login_rate_limit_window_seconds: int = 900
    register_rate_limit_requests: int = 10
    register_rate_limit_window_seconds: int = 900
    password_reset_confirm_rate_limit_requests: int = 10
    password_reset_confirm_rate_limit_window_seconds: int = 900
    trusted_proxy_ips: str = ""
    trusted_hosts: str = ""
    cors_allowed_origins: str = ""
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout_seconds: int = 30
    db_pool_recycle_seconds: int = 1800
    db_statement_timeout_ms: int = 30000
    db_ssl_required: bool = False
    allow_unencrypted_db_in_production: bool = False
    db_expected_process_count: int = 1
    db_postgres_max_connections: int = 100
    stripe_secret_key: str = ""
    stripe_publishable_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_api_base_url: str = "https://api.stripe.com"
    stripe_timeout_seconds: float = 10.0
    stripe_webhook_tolerance_seconds: int = 300
    enable_local_payment_simulation: bool = False
    outbox_poll_interval_seconds: float = 2.0
    outbox_batch_size: int = 20
    outbox_lease_ttl_seconds: int = 120
    outbox_execution_timeout_seconds: float = 30.0
    outbox_reap_interval_seconds: float = 60.0
    outbox_stale_recovery_interval_seconds: int = 60
    outbox_reconcile_interval_seconds: int = 86400
    outbox_maintenance_interval_seconds: int = 3600
    worker_heartbeat_path: str = ""
    worker_heartbeat_interval_seconds: float = 15.0
    worker_stale_threshold_seconds: int = 90
    worker_shutdown_grace_seconds: float = 25.0
    worker_repeated_failure_threshold: int = 5
    metrics_enabled: bool = True
    metrics_auth_token: str = ""
    reconciliation_alert_email: str = ""
    ses_enabled: bool = False
    allow_disabled_email_in_production: bool = False
    ses_region: str = "eu-west-1"
    ses_from_email: str = ""
    ses_access_key_id: str = ""
    ses_secret_access_key: str = ""
    ses_endpoint_url: str | None = None
    fcm_enabled: bool = False
    fcm_project_id: str = ""
    fcm_access_token: str = ""
    fcm_service_account_json: str = ""
    media_storage_backend: Literal["local", "s3"] = "local"
    media_local_root: str = ""
    media_max_upload_bytes: int = 5 * 1024 * 1024
    media_s3_bucket: str = ""
    media_s3_region: str = "eu-west-1"
    media_s3_endpoint_url: str | None = None
    media_s3_access_key_id: str = ""
    media_s3_secret_access_key: str = ""
    media_s3_key_prefix: str = ""
    media_s3_public_base_url: str | None = None
    media_s3_force_path_style: bool | None = None
    media_s3_timeout_seconds: float = 10.0
    media_s3_lifecycle_cleanup_supported: bool = True
    media_missing_object_grace_hours: int = 1
    media_orphan_scan_batch_size: int = 200
    media_missing_scan_batch_size: int = 200
    media_cleanup_advisory_lock_id: int = 391201
    openfoodfacts_base_url: str = "https://world.openfoodfacts.org"
    openfoodfacts_user_agent: str = "GroceryStorePlatform/1.0 (catalogue-enrichment)"
    openfoodfacts_timeout_seconds: float = 8.0
    openfoodfacts_max_retries: int = 2
    openfoodfacts_max_response_bytes: int = 512 * 1024
    openfoodfacts_rate_limit_requests: int = 30
    openfoodfacts_rate_limit_window_seconds: int = 60
    catalogue_enrichment_allow_external_images: bool = False
    catalogue_enrichment_allowed_image_hosts: str = "images.openfoodfacts.org"
    catalogue_enrichment_allowed_image_licenses: str = (
        "cc-by-sa-3.0,cc-by-sa-4.0,cc-by-4.0,cc-by-3.0,cc0-1.0,cc0"
    )
    catalogue_enrichment_snapshot_retention_days: int = 30
    catalogue_media_orphan_grace_hours: int = 24

    @field_validator("database_url")
    @classmethod
    def validate_asyncpg_scheme(cls, value: str) -> str:
        """Enforce the asyncpg PostgreSQL driver scheme."""
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the 'postgresql+asyncpg://' scheme.")
        return value

    @model_validator(mode="after")
    def validate_payment_simulation_safeguards(self) -> "Settings":
        """Reject local payment simulation outside APP_ENV='local' or when Stripe key is set."""
        if not self.enable_local_payment_simulation:
            return self
        if self.app_env != "local":
            raise ValueError(
                "ENABLE_LOCAL_PAYMENT_SIMULATION can only be enabled when APP_ENV is 'local'."
            )
        if self.stripe_secret_key.strip():
            raise ValueError(
                "ENABLE_LOCAL_PAYMENT_SIMULATION cannot be enabled when STRIPE_SECRET_KEY is set."
            )
        return self

    @model_validator(mode="after")
    def validate_production_safeguards(self) -> "Settings":
        """Reject debug mode, missing secrets, or dev credentials in deployed environments."""
        if self.app_env == "staging":
            if self.app_debug:
                raise ValueError("APP_DEBUG must be false when APP_ENV is 'staging'.")
            if "jwt_secret_key" in self.model_fields_set and (
                self.jwt_secret_key == _DEV_JWT_SECRET
                or len(self.jwt_secret_key) < _MIN_PROD_JWT_SECRET_LENGTH
            ):
                raise ValueError(
                    "JWT_SECRET_KEY must not use development defaults in staging (>=32 chars)."
                )
            if "outbox_encryption_key" in self.model_fields_set and (
                self.outbox_encryption_key == _DEV_OUTBOX_ENCRYPTION_KEY
                or len(self.outbox_encryption_key) < _MIN_PROD_OUTBOX_KEY_LENGTH
            ):
                raise ValueError(
                    "OUTBOX_ENCRYPTION_KEY must not use development defaults in staging "
                    "(>=32 chars)."
                )
            return self

        if self.app_env != "production":
            return self

        if self.app_debug:
            raise ValueError("APP_DEBUG must be false when APP_ENV is 'production'.")

        if "database_url" not in self.model_fields_set:
            raise ValueError(
                "DATABASE_URL must be explicitly provided when APP_ENV is 'production'."
            )

        parsed = urlsplit(self.database_url)
        username = parsed.username or ""
        password = parsed.password or ""
        hostname = (parsed.hostname or "").lower()

        if (
            username in _DEV_USERNAMES
            or password in _DEV_PASSWORDS
            or hostname in _LOCAL_HOSTS
            or not hostname
        ):
            raise ValueError(
                "Development database credentials or local defaults are not allowed in production."
            )

        if (
            "jwt_secret_key" not in self.model_fields_set
            or self.jwt_secret_key == _DEV_JWT_SECRET
            or len(self.jwt_secret_key) < _MIN_PROD_JWT_SECRET_LENGTH
        ):
            raise ValueError(
                "JWT_SECRET_KEY must be explicitly provided with at least 32 characters in "
                "production."
            )

        if (
            "outbox_encryption_key" not in self.model_fields_set
            or self.outbox_encryption_key == _DEV_OUTBOX_ENCRYPTION_KEY
            or len(self.outbox_encryption_key) < _MIN_PROD_OUTBOX_KEY_LENGTH
        ):
            raise ValueError(
                "OUTBOX_ENCRYPTION_KEY must be explicitly provided with at least 32 characters in "
                "production."
            )

        return self

    @model_validator(mode="after")
    def validate_database_connection_budget(self) -> "Settings":
        """Validate SQLAlchemy pool bounds and deployment-wide PostgreSQL connection budget."""
        if self.db_pool_size < 1 or self.db_max_overflow < 0:
            raise ValueError("DB_POOL_SIZE must be >= 1 and DB_MAX_OVERFLOW must be >= 0.")
        if self.db_pool_timeout_seconds < 1 or self.db_pool_recycle_seconds < 60:
            raise ValueError(
                "DB_POOL_TIMEOUT_SECONDS must be >= 1 and DB_POOL_RECYCLE_SECONDS must be >= 60."
            )
        if self.db_expected_process_count < 1 or self.db_postgres_max_connections < 1:
            raise ValueError(
                "DB_EXPECTED_PROCESS_COUNT and DB_POSTGRES_MAX_CONNECTIONS must be >= 1."
            )
        per_process = self.db_pool_size + self.db_max_overflow
        total_budget = per_process * self.db_expected_process_count
        if total_budget > self.db_postgres_max_connections:
            raise ValueError(
                f"Configured DB pool budget ({per_process} connections * "
                f"{self.db_expected_process_count} processes = {total_budget}) exceeds "
                f"DB_POSTGRES_MAX_CONNECTIONS ({self.db_postgres_max_connections})."
            )
        return self

    def parse_cors_allowed_origins(self) -> list[str]:
        """Return validated normalized CORS origin entries."""
        if not self.cors_allowed_origins.strip():
            return []
        origins: list[str] = []
        for raw_entry in self.cors_allowed_origins.split(","):
            entry = raw_entry.strip().rstrip("/")
            if not entry:
                continue
            if entry not in origins:
                origins.append(entry)
        return origins

    def parse_trusted_hosts(self) -> list[str]:
        """Return validated normalized TrustedHostMiddleware hostname entries."""
        if not self.trusted_hosts.strip():
            return []
        hosts: list[str] = []
        for raw_entry in self.trusted_hosts.split(","):
            entry = raw_entry.strip()
            if not entry:
                continue
            if entry not in hosts:
                hosts.append(entry)
        return hosts

    @model_validator(mode="after")
    def validate_network_and_proxy_settings(self) -> "Settings":
        """Validate TRUSTED_PROXY_IPS CIDRs, CORS_ALLOWED_ORIGINS, and TRUSTED_HOSTS."""
        if self.trusted_proxy_ips.strip():
            for raw_entry in self.trusted_proxy_ips.split(","):
                entry = raw_entry.strip()
                if not entry:
                    continue
                try:
                    ipaddress.ip_network(entry, strict=False)
                except ValueError as exc:
                    raise ValueError(
                        f"TRUSTED_PROXY_IPS contains invalid IP or CIDR '{entry}'."
                    ) from exc

        for origin in self.parse_cors_allowed_origins():
            if origin == "*":
                if self.app_env in {"staging", "production"}:
                    raise ValueError(
                        "CORS_ALLOWED_ORIGINS cannot contain '*' in staging or production."
                    )
                continue
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.path
                or parsed.query
                or parsed.fragment
                or parsed.username
                or parsed.password
            ):
                raise ValueError(f"CORS_ALLOWED_ORIGINS contains invalid origin '{origin}'.")
            if self.app_env in {"staging", "production"} and parsed.scheme != "https":
                raise ValueError("CORS_ALLOWED_ORIGINS must use HTTPS in staging and production.")

        for host in self.parse_trusted_hosts():
            if "*" in host:
                if self.app_env in {"staging", "production"}:
                    raise ValueError(
                        "TRUSTED_HOSTS cannot contain wildcard patterns in staging or production."
                    )
                if host == "*":
                    continue
            if any(ch.isspace() for ch in host) or "/" in host or "://" in host:
                raise ValueError(f"TRUSTED_HOSTS contains invalid host pattern '{host}'.")

        return self

    @model_validator(mode="after")
    def validate_media_storage_settings(self) -> "Settings":
        """Validate media upload limits, S3 configuration, and enrichment capabilities."""
        if (
            self.media_max_upload_bytes < 1
            or self.media_s3_timeout_seconds <= 0
            or self.media_missing_object_grace_hours < 1
            or self.media_orphan_scan_batch_size < 1
            or self.media_missing_scan_batch_size < 1
        ):
            raise ValueError(
                "Media upload size, timeout, scan batch sizes, and missing-object grace bounds "
                "must be positive."
            )

        if self.media_storage_backend == "s3":
            clean_bucket = self.media_s3_bucket.strip()
            if (
                not clean_bucket
                or not _S3_BUCKET_RE.fullmatch(clean_bucket)
                or ".." in clean_bucket
            ):
                raise ValueError("MEDIA_S3_BUCKET must be a valid S3 bucket name.")
            clean_region = self.media_s3_region.strip()
            if not clean_region or not _S3_REGION_RE.fullmatch(clean_region):
                raise ValueError("MEDIA_S3_REGION must be a valid AWS/S3 region identifier.")
            if not self.media_s3_access_key_id.strip():
                raise ValueError(
                    "MEDIA_S3_ACCESS_KEY_ID must be configured when MEDIA_STORAGE_BACKEND='s3'."
                )
            if not self.media_s3_secret_access_key.strip():
                raise ValueError(
                    "MEDIA_S3_SECRET_ACCESS_KEY must be configured when MEDIA_STORAGE_BACKEND='s3'."
                )
            prefix = self.media_s3_key_prefix.strip().strip("/")
            if prefix and (".." in prefix.split("/") or not _S3_KEY_PREFIX_RE.fullmatch(prefix)):
                raise ValueError(
                    "MEDIA_S3_KEY_PREFIX contains invalid path segments or characters."
                )
            for label, raw_url in (
                ("MEDIA_S3_ENDPOINT_URL", self.media_s3_endpoint_url),
                ("MEDIA_S3_PUBLIC_BASE_URL", self.media_s3_public_base_url),
            ):
                if raw_url and raw_url.strip():
                    parsed = urlsplit(raw_url.strip())
                    if (
                        parsed.scheme not in {"http", "https"}
                        or not parsed.netloc
                        or parsed.username
                        or parsed.password
                        or parsed.query
                        or parsed.fragment
                    ):
                        raise ValueError(f"{label} must be a valid HTTP/HTTPS URL.")
                    if (
                        label == "MEDIA_S3_ENDPOINT_URL"
                        and self.app_env in {"staging", "production"}
                        and parsed.scheme != "https"
                    ):
                        raise ValueError(
                            "MEDIA_S3_ENDPOINT_URL must use HTTPS in staging and production."
                        )

        if self.catalogue_enrichment_allow_external_images:
            if self.app_env in {"staging", "production"} and self.media_storage_backend != "s3":
                raise ValueError(
                    "Persistent media storage is required before enabling external catalogue "
                    "image ingestion in staging or production."
                )
            if self.media_storage_backend == "s3" and not self.media_s3_lifecycle_cleanup_supported:
                raise ValueError(
                    "External catalogue image ingestion requires a storage provider with "
                    "lifecycle cleanup capability."
                )

        return self

    @model_validator(mode="after")
    def validate_catalogue_enrichment_settings(self) -> "Settings":
        """Validate Open Food Facts timeout, retry, rate-limit, and retention bounds."""
        if (
            self.openfoodfacts_timeout_seconds <= 0
            or self.openfoodfacts_max_retries < 0
            or self.openfoodfacts_rate_limit_requests < 1
            or self.openfoodfacts_rate_limit_window_seconds < 1
            or self.catalogue_enrichment_snapshot_retention_days < 1
            or self.catalogue_media_orphan_grace_hours < 1
        ):
            raise ValueError(
                "Catalogue enrichment timeout, rate-limit, and retention bounds must be positive."
            )
        return self

    @model_validator(mode="after")
    def validate_worker_reliability_settings(self) -> "Settings":
        """Validate worker heartbeat cadence, staleness threshold, and shutdown drain bounds."""
        if (
            self.worker_heartbeat_interval_seconds <= 0
            or self.worker_stale_threshold_seconds < 5
            or self.worker_shutdown_grace_seconds <= 0
            or self.worker_repeated_failure_threshold < 1
        ):
            raise ValueError(
                "Worker heartbeat interval, stale threshold (>=5s), shutdown grace, and failure "
                "threshold bounds must be positive."
            )
        return self

    def validate_production_integrations(self) -> None:
        """Fail fast at service startup if required deployed integrations are unconfigured."""
        if self.app_env in {"staging", "production"}:
            if self.media_storage_backend != "s3":
                raise ValueError(
                    "Persistent media storage (MEDIA_STORAGE_BACKEND=s3) is mandatory when "
                    "APP_ENV is 'staging' or 'production'."
                )
            if not self.media_s3_lifecycle_cleanup_supported:
                raise ValueError(
                    "Configured S3 storage must support lifecycle cleanup in staging and "
                    "production."
                )
            if self.metrics_enabled and len(self.metrics_auth_token.strip()) < 32:
                raise ValueError(
                    "METRICS_AUTH_TOKEN must be explicitly configured with at least 32 "
                    "characters when METRICS_ENABLED=true in staging or production."
                )
            if self.app_env == "production":
                if self.media_s3_endpoint_url and self.media_s3_endpoint_url.strip():
                    ep_host = (urlsplit(self.media_s3_endpoint_url.strip()).hostname or "").lower()
                    if ep_host in _LOCAL_HOSTS:
                        raise ValueError(
                            "MEDIA_S3_ENDPOINT_URL cannot target localhost/loopback in production."
                        )
                if self.media_s3_public_base_url and self.media_s3_public_base_url.strip():
                    pub_parsed = urlsplit(self.media_s3_public_base_url.strip())
                    if pub_parsed.scheme != "https":
                        raise ValueError("MEDIA_S3_PUBLIC_BASE_URL must use HTTPS in production.")
                    if (pub_parsed.hostname or "").lower() in _LOCAL_HOSTS:
                        raise ValueError(
                            "MEDIA_S3_PUBLIC_BASE_URL cannot target localhost/loopback in "
                            "production."
                        )

        if self.app_env != "production":
            return

        if not self.db_ssl_required and not self.allow_unencrypted_db_in_production:
            raise ValueError(
                "DB_SSL_REQUIRED must be true in production unless "
                "ALLOW_UNENCRYPTED_DB_IN_PRODUCTION=true is explicitly set."
            )

        for label, raw_url in (
            ("STRIPE_API_BASE_URL", self.stripe_api_base_url),
            ("OPENFOODFACTS_BASE_URL", self.openfoodfacts_base_url),
            ("SES_ENDPOINT_URL", self.ses_endpoint_url),
        ):
            if raw_url and raw_url.strip():
                parsed_url = urlsplit(raw_url.strip())
                if (
                    parsed_url.scheme != "https"
                    or (parsed_url.hostname or "").lower() in _LOCAL_HOSTS
                ):
                    raise ValueError(
                        f"{label} must use public HTTPS in production (received invalid/local URL)."
                    )

        secret_key = self.stripe_secret_key.strip()
        if not secret_key:
            raise ValueError("STRIPE_SECRET_KEY must be configured when APP_ENV is 'production'.")
        if secret_key.startswith(("sk_test_", "rk_test_")):
            raise ValueError(
                "STRIPE_SECRET_KEY cannot use a Stripe test key ('sk_test_' / 'rk_test_') when "
                "APP_ENV is 'production'."
            )
        pub_key = self.stripe_publishable_key.strip()
        if pub_key.startswith("pk_test_"):
            raise ValueError(
                "STRIPE_PUBLISHABLE_KEY cannot use a Stripe test key ('pk_test_') when "
                "APP_ENV is 'production'."
            )
        webhook_secret = self.stripe_webhook_secret.strip()
        if not webhook_secret:
            raise ValueError(
                "STRIPE_WEBHOOK_SECRET must be configured when APP_ENV is 'production'."
            )
        if not webhook_secret.startswith("whsec_"):
            raise ValueError(
                "STRIPE_WEBHOOK_SECRET must be a valid Stripe signing secret ('whsec_...') when "
                "APP_ENV is 'production'."
            )
        if self.ses_enabled:
            if (
                not self.ses_from_email.strip()
                or not self.ses_access_key_id.strip()
                or not self.ses_secret_access_key.strip()
            ):
                raise ValueError(
                    "SES_FROM_EMAIL, SES_ACCESS_KEY_ID, and SES_SECRET_ACCESS_KEY must be "
                    "configured when SES_ENABLED=true in production."
                )
            if not self.reconciliation_alert_email.strip():
                raise ValueError(
                    "RECONCILIATION_ALERT_EMAIL must be configured when SES_ENABLED=true in "
                    "production."
                )
        elif not self.allow_disabled_email_in_production:
            raise ValueError(
                "SES_ENABLED must be true in production unless "
                "ALLOW_DISABLED_EMAIL_IN_PRODUCTION=true is explicitly set."
            )
        if self.fcm_enabled and (
            not self.fcm_project_id.strip() or not self.fcm_service_account_json.strip()
        ):
            raise ValueError(
                "FCM_PROJECT_ID and FCM_SERVICE_ACCOUNT_JSON must be configured when "
                "FCM_ENABLED=true in production."
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
