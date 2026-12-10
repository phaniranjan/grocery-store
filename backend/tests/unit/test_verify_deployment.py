from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import patch

import httpx
import pytest
from app.config import Settings
from scripts.verify_deployment import (
    CheckResult,
    CheckStatus,
    evaluate_exit_code,
    main,
    verify_s3_storage,
    verify_ses_integration,
    verify_smoke_endpoints,
    verify_stripe_integration,
)

pytestmark = pytest.mark.unit


class _InMemoryS3Transport:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}

    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.lstrip("/")
        # Path-style: bucket/key...
        parts = path.split("/", 1)
        key = parts[1] if len(parts) > 1 else ""
        if request.method == "PUT" and key:
            self.objects[key] = request.content
            self.content_types[key] = request.headers.get("content-type", "image/png")
            return httpx.Response(200)
        if request.method == "HEAD" and key:
            if key in self.objects:
                return httpx.Response(200)
            return httpx.Response(404)
        if request.method == "GET" and not key and request.url.params.get("list-type") == "2":
            prefix = request.url.params.get("prefix", "")
            matched = [k for k in sorted(self.objects) if k.startswith(prefix)]
            items_xml = "".join(
                f"<Contents><Key>{k}</Key><LastModified>2026-12-10T09:00:00Z</LastModified></Contents>"
                for k in matched
            )
            xml_body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<ListBucketResult>"
                "<IsTruncated>false</IsTruncated>"
                f"{items_xml}"
                "</ListBucketResult>"
            )
            return httpx.Response(200, text=xml_body, headers={"Content-Type": "application/xml"})
        if request.method == "GET" and key:
            if key not in self.objects:
                return httpx.Response(404)
            return httpx.Response(
                200,
                content=self.objects[key],
                headers={"Content-Type": self.content_types[key]},
            )
        if request.method == "DELETE" and key:
            self.objects.pop(key, None)
            self.content_types.pop(key, None)
            return httpx.Response(204)
        return httpx.Response(400)


@pytest.mark.asyncio
async def test_verify_s3_storage_runs_canary_lifecycle_and_cleans_up() -> None:
    s3_mem = _InMemoryS3Transport()
    settings = Settings(
        app_env="staging",
        media_storage_backend="s3",
        media_s3_bucket="grocery-staging-media",
        media_s3_region="eu-west-1",
        media_s3_endpoint_url="https://s3.staging.example.internal",
        media_s3_access_key_id="AKIA_STAGING",
        media_s3_secret_access_key="staging-secret-key-do-not-leak",
        media_s3_key_prefix="staging/catalogue",
        media_s3_force_path_style=True,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(s3_mem.handler)) as client:
        result = await verify_s3_storage(settings, http_client=client)

    assert result.status == CheckStatus.PASS
    assert s3_mem.objects == {}
    assert "staging-secret-key-do-not-leak" not in result.detail


@pytest.mark.asyncio
async def test_verify_stripe_integration_checks_live_key_prefix_and_sanitizes_errors() -> None:
    async def stripe_ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/balance"
        assert request.headers["authorization"] == "Bearer sk_live_example_12345"
        return httpx.Response(200, json={"object": "balance", "livemode": True})

    prod_settings = Settings(
        app_env="production",
        app_debug=False,
        database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        jwt_secret_key="prod-only-cryptographically-random-secret-key-64bytes",
        outbox_encryption_key="prod-only-outbox-encryption-secret-key-64bytes",
        stripe_secret_key="sk_live_example_12345",
        stripe_publishable_key="pk_live_example_12345",
        stripe_webhook_secret="whsec_live_12345",
        metrics_auth_token="prod-only-metrics-auth-token-at-least-32bytes",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(stripe_ok_handler)) as client:
        ok = await verify_stripe_integration(prod_settings, http_client=client)
    assert ok.status == CheckStatus.PASS
    assert ok.details["livemode"] is True

    async def stripe_fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401, json={"error": {"message": "Invalid API Key sk_live_example_12345"}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(stripe_fail_handler)) as client:
        fail = await verify_stripe_integration(prod_settings, http_client=client)
    assert fail.status == CheckStatus.FAIL
    assert "sk_live_example_12345" not in fail.detail


@pytest.mark.asyncio
async def test_verify_ses_integration_checks_sigv4_account_and_sanitizes_secrets() -> None:
    async def ses_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/email/account"
        assert "AWS4-HMAC-SHA256" in request.headers.get("authorization", "")
        return httpx.Response(
            200,
            json={
                "ProductionAccessEnabled": True,
                "SendingEnabled": True,
                "SendQuota": {"Max24HourSend": 50000.0, "SentLast24Hours": 12.0},
            },
        )

    settings = Settings(
        app_env="production",
        app_debug=False,
        database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        jwt_secret_key="prod-only-cryptographically-random-secret-key-64bytes",
        outbox_encryption_key="prod-only-outbox-encryption-secret-key-64bytes",
        ses_enabled=True,
        ses_region="eu-west-1",
        ses_from_email="noreply@grocerystore.ie",
        ses_access_key_id="AKIA_SES_KEY",
        ses_secret_access_key="ses-super-secret-do-not-print",
        reconciliation_alert_email="finance@grocerystore.ie",
        metrics_auth_token="prod-only-metrics-auth-token-at-least-32bytes",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(ses_handler)) as client:
        res = await verify_ses_integration(
            settings,
            http_client=client,
            now_fn=lambda: datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
        )
    assert res.status == CheckStatus.PASS
    assert res.details["production_access_enabled"] is True
    assert "ses-super-secret-do-not-print" not in res.detail


@pytest.mark.asyncio
async def test_verify_ses_production_and_staging_gate_and_exit_code_semantics() -> None:
    prod_base = {
        "app_env": "production",
        "app_debug": False,
        "database_url": "postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        "jwt_secret_key": "prod-only-cryptographically-random-secret-key-64bytes",
        "outbox_encryption_key": "prod-only-outbox-encryption-secret-key-64bytes",
        "ses_region": "eu-west-1",
        "ses_from_email": "noreply@grocerystore.ie",
        "ses_access_key_id": "AKIA_SES_KEY",
        "ses_secret_access_key": "ses-super-secret-do-not-print",
        "reconciliation_alert_email": "finance@grocerystore.ie",
        "metrics_auth_token": "prod-only-metrics-auth-token-at-least-32bytes",
    }

    # 1. Production SES enabled + ProductionAccessEnabled=false (sandbox) -> FAIL
    async def sandbox_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"ProductionAccessEnabled": False, "SendingEnabled": True},
        )

    prod_settings = Settings(**{**prod_base, "ses_enabled": True})  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.MockTransport(sandbox_handler)) as client:
        prod_sandbox = await verify_ses_integration(prod_settings, http_client=client)
    assert prod_sandbox.status == CheckStatus.FAIL
    assert prod_sandbox.mandatory is True
    assert "sandbox" in prod_sandbox.detail.lower()
    assert "ses-super-secret-do-not-print" not in prod_sandbox.detail

    # 2. Production SES disabled -> FAIL (even if allow_disabled_email_in_production=True)
    prod_disabled = Settings(
        **{
            **prod_base,
            "ses_enabled": False,
            "allow_disabled_email_in_production": True,
        }  # type: ignore[arg-type]
    )
    prod_disabled_res = await verify_ses_integration(prod_disabled)
    assert prod_disabled_res.status == CheckStatus.FAIL
    assert prod_disabled_res.mandatory is True

    # 3. Staging SES sandbox -> PASS with explicit sandbox status
    staging_settings = Settings(
        app_env="staging",
        ses_enabled=True,
        ses_region="eu-west-1",
        ses_from_email="staging-noreply@grocerystore.ie",
        ses_access_key_id="AKIA_STAGE",
        ses_secret_access_key="stage-ses-secret",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(sandbox_handler)) as client:
        staging_sandbox = await verify_ses_integration(staging_settings, http_client=client)
    assert staging_sandbox.status == CheckStatus.PASS
    assert staging_sandbox.details["ses_mode"] == "sandbox"
    assert "sandbox" in staging_sandbox.detail.lower()

    # 4. Non-production optional SES disabled -> SKIP (and exit code 0 when optional)
    local_disabled = Settings(app_env="local", ses_enabled=False)
    local_res = await verify_ses_integration(local_disabled)
    assert local_res.status == CheckStatus.SKIP
    assert local_res.mandatory is False
    assert evaluate_exit_code([local_res], local_disabled) == 0

    # 5. Mandatory skipped check in production MUST fail CLI exit code (non-zero)
    forced_skip_in_prod = CheckResult(
        name="ses",
        status=CheckStatus.SKIP,
        detail="unexpected skip",
        duration_ms=1.0,
        mandatory=True,
    )
    assert evaluate_exit_code([forced_skip_in_prod], prod_settings) == 1


def test_verify_deployment_cli_exits_nonzero_when_mandatory_check_skips() -> None:
    prod_settings = Settings(
        app_env="production",
        app_debug=False,
        database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        jwt_secret_key="prod-only-cryptographically-random-secret-key-64bytes",
        outbox_encryption_key="prod-only-outbox-encryption-secret-key-64bytes",
        ses_enabled=True,
        ses_region="eu-west-1",
        ses_from_email="noreply@grocerystore.ie",
        ses_access_key_id="AKIA_SES_KEY",
        ses_secret_access_key="ses-super-secret-do-not-print",
        reconciliation_alert_email="finance@grocerystore.ie",
        metrics_auth_token="prod-only-metrics-auth-token-at-least-32bytes",
    )

    async def _return_skip(*_args: object, **_kwargs: object) -> CheckResult:
        return CheckResult(
            name="ses",
            status=CheckStatus.SKIP,
            detail="simulated skip",
            duration_ms=1.0,
            mandatory=False,
        )

    with (
        patch("scripts.verify_deployment.get_settings", return_value=prod_settings),
        patch("scripts.verify_deployment.verify_ses_integration", side_effect=_return_skip),
    ):
        assert main(["--check", "ses"]) == 1


@pytest.mark.asyncio
async def test_verify_smoke_endpoints_checks_health_metrics_auth_and_correlation() -> None:
    metrics_token = "smoke-metrics-secret-token-32bytes!!"

    async def smoke_handler(request: httpx.Request) -> httpx.Response:
        corr = request.headers.get("x-correlation-id", "generated")
        headers = {"X-Correlation-ID": corr, "X-Request-ID": corr}
        if request.url.host == "api.example":
            if request.url.path == "/health/live":
                return httpx.Response(200, json={"status": "ok"}, headers=headers)
            if request.url.path == "/health/ready":
                return httpx.Response(
                    200, json={"status": "ready", "database": "ok"}, headers=headers
                )
            if request.url.path == "/health/workers":
                return httpx.Response(
                    200, json={"status": "ok", "stale_workers": 0}, headers=headers
                )
            if request.url.path == "/metrics":
                if request.headers.get("authorization") != f"Bearer {metrics_token}":
                    return httpx.Response(401, json={"detail": "unauthorized"}, headers=headers)
                return httpx.Response(
                    200,
                    text="# TYPE http_requests_total counter\nhttp_requests_total 1\n",
                    headers={**headers, "Cache-Control": "no-store"},
                )
        if request.url.host == "web.example" and request.url.path == "/api/health":
            return httpx.Response(200, json={"status": "ok"}, headers=headers)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(smoke_handler)) as client:
        res = await verify_smoke_endpoints(
            api_base_url="https://api.example",
            web_base_url="https://web.example",
            metrics_auth_token=metrics_token,
            http_client=client,
            correlation_id="corr-smoke-3g123",
        )
    assert res.status == CheckStatus.PASS
    assert res.details["metrics_auth_enforced"] is True
    assert metrics_token not in res.detail
