"""Pre-cutover and post-deploy verification probes (S3 lifecycle, Stripe, SES, HTTP smoke)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from app.config import Settings, get_settings
from app.core.aws_sigv4 import sign_aws_v4
from app.core.logging import redact_sensitive_text
from app.modules.catalogue.storage import S3MediaStorageProvider
from app.modules.catalogue.storage_factory import (
    build_media_storage_provider,
    validate_storage_capabilities,
)

# Tiny valid 1x1 PNG binary used strictly for S3 canary upload/read/list/delete checks.
_CANARY_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\nIDATx\x9cc`\x00\x00\x00\x02"
    b"\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)
_CANARY_SENTINEL_PRODUCT_UUID = "00000000-0000-0000-0000-000000000000"


class CheckStatus(StrEnum):
    """Structured deployment check outcome."""

    PASS = "PASS"
    FAIL = "FAIL"
    SKIP = "SKIP"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Single deployment readiness verification outcome without sensitive secrets."""

    name: str
    status: CheckStatus
    detail: str
    duration_ms: float
    details: dict[str, Any] = field(default_factory=dict)
    mandatory: bool = False


MANDATORY_CHECKS_BY_ENV: dict[str, frozenset[str]] = {
    "production": frozenset({"config", "s3_storage", "stripe", "ses", "smoke_endpoints"}),
    "staging": frozenset({"config", "s3_storage", "stripe", "smoke_endpoints"}),
    "local": frozenset(),
    "test": frozenset(),
}


def is_mandatory_check(check_name: str, settings: Settings) -> bool:
    """Return True if the named check must PASS (never SKIP or FAIL) in the current environment."""
    return check_name in MANDATORY_CHECKS_BY_ENV.get(settings.app_env, frozenset())


def evaluate_exit_code(results: Sequence[CheckResult], settings: Settings) -> int:
    """Return non-zero if any check failed OR any mandatory check was skipped."""
    for res in results:
        if res.status == CheckStatus.FAIL:
            return 1
        if res.status == CheckStatus.SKIP and (
            res.mandatory or is_mandatory_check(res.name, settings)
        ):
            return 1
    return 0


def _scrub_secret_values(text: str, *secrets: str) -> str:
    cleaned = redact_sensitive_text(text)
    for secret in secrets:
        if secret and secret.strip():
            cleaned = cleaned.replace(secret, "***")
    return cleaned


async def verify_s3_storage(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> CheckResult:
    """Run live S3 canary upload -> exists -> get -> ListObjectsV2 lifecycle scan -> delete."""
    started = time.monotonic()
    if settings.media_storage_backend != "s3":
        return CheckResult(
            name="s3_storage",
            status=CheckStatus.FAIL,
            detail="MEDIA_STORAGE_BACKEND must be 's3' for live S3 storage verification.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
        )

    probe_key = f"products/{_CANARY_SENTINEL_PRODUCT_UUID}/{uuid4().hex}.png"
    uploaded = False
    provider: S3MediaStorageProvider | None = None
    try:
        built = build_media_storage_provider(settings)
        validate_storage_capabilities(settings=settings, storage=built)
        if not isinstance(built, S3MediaStorageProvider):
            raise TypeError("Expected S3MediaStorageProvider instance.")
        provider = S3MediaStorageProvider(
            bucket=settings.media_s3_bucket,
            region=settings.media_s3_region,
            access_key_id=settings.media_s3_access_key_id,
            secret_access_key=settings.media_s3_secret_access_key,
            endpoint_url=settings.media_s3_endpoint_url,
            key_prefix=settings.media_s3_key_prefix,
            public_base_url=settings.media_s3_public_base_url,
            force_path_style=settings.media_s3_force_path_style,
            timeout_seconds=settings.media_s3_timeout_seconds,
            supports_lifecycle_cleanup=settings.media_s3_lifecycle_cleanup_supported,
            http_client=http_client,
        )

        stored = await provider.put_bytes(
            storage_key=probe_key,
            data=_CANARY_PNG_BYTES,
            content_type="image/png",
        )
        uploaded = True
        if not await provider.object_exists(probe_key):
            raise RuntimeError("Uploaded S3 canary object reported missing on HEAD.")
        fetched = await provider.get_bytes(probe_key)
        expected_sha = hashlib.sha256(_CANARY_PNG_BYTES).hexdigest()
        if fetched is None or hashlib.sha256(fetched.content).hexdigest() != expected_sha:
            raise RuntimeError("Downloaded S3 canary object checksum did not match.")

        scan_page = await provider.scan_objects_older_than(
            cutoff=datetime.now(UTC) + timedelta(minutes=2),
            limit=500,
        )
        if probe_key not in scan_page.keys:
            raise RuntimeError("S3 ListObjectsV2 lifecycle scan did not list uploaded canary.")

        await provider.delete_object(probe_key)
        uploaded = False
        if await provider.object_exists(probe_key):
            raise RuntimeError("Deleted S3 canary object still exists.")

        return CheckResult(
            name="s3_storage",
            status=CheckStatus.PASS,
            detail="Verified S3 put/head/get/ListObjectsV2 lifecycle scan/delete canary.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
            details={
                "bucket": settings.media_s3_bucket,
                "key_prefix": settings.media_s3_key_prefix,
                "checksum_verified": stored.sha256_checksum == expected_sha,
            },
        )
    except Exception as exc:
        if uploaded and provider is not None:
            with contextlib.suppress(Exception):
                await provider.delete_object(probe_key)
        return CheckResult(
            name="s3_storage",
            status=CheckStatus.FAIL,
            detail=_scrub_secret_values(
                f"S3 verification failed ({type(exc).__name__}): {exc}",
                settings.media_s3_access_key_id,
                settings.media_s3_secret_access_key,
            ),
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
        )


async def verify_stripe_integration(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> CheckResult:
    """Verify Stripe secret/webhook configuration and read-only GET /v1/balance auth."""
    started = time.monotonic()
    secret = settings.stripe_secret_key.strip()
    if not secret:
        return CheckResult(
            name="stripe",
            status=CheckStatus.FAIL,
            detail="STRIPE_SECRET_KEY is not configured.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
        )
    if settings.app_env == "production" and secret.startswith(("sk_test_", "rk_test_")):
        return CheckResult(
            name="stripe",
            status=CheckStatus.FAIL,
            detail="STRIPE_SECRET_KEY uses a Stripe test key in production.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
        )
    webhook_secret = settings.stripe_webhook_secret.strip()
    if not webhook_secret.startswith("whsec_"):
        return CheckResult(
            name="stripe",
            status=CheckStatus.FAIL,
            detail="STRIPE_WEBHOOK_SECRET must be set with 'whsec_' prefix.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
        )

    url = f"{settings.stripe_api_base_url.rstrip('/')}/v1/balance"
    headers = {"Authorization": f"Bearer {secret}"}
    try:
        if http_client is not None:
            resp = await http_client.get(url, headers=headers)
        else:
            async with httpx.AsyncClient(
                timeout=settings.stripe_timeout_seconds,
                trust_env=False,
            ) as client:
                resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            return CheckResult(
                name="stripe",
                status=CheckStatus.FAIL,
                detail=_scrub_secret_values(
                    f"Stripe /v1/balance returned HTTP {resp.status_code}.",
                    secret,
                    webhook_secret,
                ),
                duration_ms=round((time.monotonic() - started) * 1000.0, 2),
            )
        payload = resp.json()
        return CheckResult(
            name="stripe",
            status=CheckStatus.PASS,
            detail="Verified Stripe API credentials and webhook signing config.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
            details={"livemode": bool(payload.get("livemode", False))},
        )
    except Exception as exc:
        return CheckResult(
            name="stripe",
            status=CheckStatus.FAIL,
            detail=_scrub_secret_values(
                f"Stripe verification error ({type(exc).__name__}): {exc}",
                secret,
                webhook_secret,
            ),
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
        )


async def verify_ses_integration(
    settings: Settings,
    *,
    http_client: httpx.AsyncClient | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> CheckResult:
    """Verify AWS SES v2 SigV4 credentials, active sending, and production sandbox exit."""
    started = time.monotonic()
    mandatory = is_mandatory_check("ses", settings)
    if not settings.ses_enabled:
        if settings.app_env == "production":
            return CheckResult(
                name="ses",
                status=CheckStatus.FAIL,
                detail="SES_ENABLED must be true in production (disabled SES cannot pass go-live).",
                duration_ms=round((time.monotonic() - started) * 1000.0, 2),
                mandatory=True,
            )
        return CheckResult(
            name="ses",
            status=CheckStatus.SKIP,
            detail="SES_ENABLED is false; SES check skipped in non-production environment.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
            mandatory=mandatory,
        )
    if (
        not settings.ses_from_email.strip()
        or not settings.ses_access_key_id.strip()
        or not settings.ses_secret_access_key.strip()
    ):
        return CheckResult(
            name="ses",
            status=CheckStatus.FAIL,
            detail="SES_FROM_EMAIL, SES_ACCESS_KEY_ID, or SES_SECRET_ACCESS_KEY is missing.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
            mandatory=mandatory,
        )

    endpoint = (
        settings.ses_endpoint_url.strip()
        if settings.ses_endpoint_url and settings.ses_endpoint_url.strip()
        else f"https://email.{settings.ses_region}.amazonaws.com"
    )
    host = urlsplit(endpoint).netloc
    path = "/v2/email/account"
    headers = sign_aws_v4(
        method="GET",
        host=host,
        path=path,
        body=b"",
        region=settings.ses_region,
        service="ses",
        access_key_id=settings.ses_access_key_id.strip(),
        secret_access_key=settings.ses_secret_access_key.strip(),
        now=(now_fn or (lambda: datetime.now(UTC)))(),
    )
    url = f"{endpoint.rstrip('/')}{path}"
    try:
        if http_client is not None:
            resp = await http_client.get(url, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            return CheckResult(
                name="ses",
                status=CheckStatus.FAIL,
                detail=_scrub_secret_values(
                    f"SES account verification returned HTTP {resp.status_code}.",
                    settings.ses_access_key_id,
                    settings.ses_secret_access_key,
                ),
                duration_ms=round((time.monotonic() - started) * 1000.0, 2),
                mandatory=mandatory,
            )
        payload = resp.json()
        sending_enabled = bool(payload.get("SendingEnabled", True))
        prod_access = bool(payload.get("ProductionAccessEnabled", False))
        if not sending_enabled:
            return CheckResult(
                name="ses",
                status=CheckStatus.FAIL,
                detail="SES account SendingEnabled is false.",
                duration_ms=round((time.monotonic() - started) * 1000.0, 2),
                details={
                    "production_access_enabled": prod_access,
                    "sending_enabled": sending_enabled,
                    "region": settings.ses_region,
                },
                mandatory=mandatory,
            )
        if not prod_access:
            if settings.app_env == "production":
                return CheckResult(
                    name="ses",
                    status=CheckStatus.FAIL,
                    detail=(
                        "SES account is still in sandbox mode (ProductionAccessEnabled=false); "
                        "production go-live requires production SES access."
                    ),
                    duration_ms=round((time.monotonic() - started) * 1000.0, 2),
                    details={
                        "production_access_enabled": False,
                        "sending_enabled": True,
                        "ses_mode": "sandbox",
                        "region": settings.ses_region,
                    },
                    mandatory=True,
                )
            return CheckResult(
                name="ses",
                status=CheckStatus.PASS,
                detail=(
                    "Verified SES SigV4 credentials in SANDBOX mode "
                    "(ProductionAccessEnabled=false; verified recipients only)."
                ),
                duration_ms=round((time.monotonic() - started) * 1000.0, 2),
                details={
                    "production_access_enabled": False,
                    "sending_enabled": True,
                    "ses_mode": "sandbox",
                    "region": settings.ses_region,
                },
                mandatory=mandatory,
            )
        return CheckResult(
            name="ses",
            status=CheckStatus.PASS,
            detail="Verified SES SigV4 account credentials and production sending access.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
            details={
                "production_access_enabled": True,
                "sending_enabled": sending_enabled,
                "ses_mode": "production",
                "region": settings.ses_region,
            },
            mandatory=mandatory,
        )
    except Exception as exc:
        return CheckResult(
            name="ses",
            status=CheckStatus.FAIL,
            detail=_scrub_secret_values(
                f"SES verification error ({type(exc).__name__}): {exc}",
                settings.ses_access_key_id,
                settings.ses_secret_access_key,
            ),
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
            mandatory=mandatory,
        )


async def verify_smoke_endpoints(
    *,
    api_base_url: str,
    web_base_url: str | None = None,
    metrics_auth_token: str = "",
    http_client: httpx.AsyncClient | None = None,
    correlation_id: str | None = None,
) -> CheckResult:
    """Execute post-deploy smoke checks across live/ready/workers, /metrics auth, and BFF health."""
    started = time.monotonic()
    corr = correlation_id or f"smoke-{uuid4().hex[:12]}"
    req_headers = {"X-Correlation-ID": corr}
    api_base = api_base_url.rstrip("/")

    async def _get(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> httpx.Response:
        return await client.get(url, headers=headers)

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=10.0, trust_env=False)
    try:
        live = await _get(client, f"{api_base}/health/live", req_headers)
        if live.status_code != 200 or live.headers.get("x-correlation-id") != corr:
            raise RuntimeError(f"/health/live check failed (status={live.status_code}).")

        ready = await _get(client, f"{api_base}/health/ready", req_headers)
        if ready.status_code != 200:
            raise RuntimeError(f"/health/ready check failed (status={ready.status_code}).")

        workers = await _get(client, f"{api_base}/health/workers", req_headers)
        if workers.status_code != 200:
            raise RuntimeError(f"/health/workers check failed (status={workers.status_code}).")

        metrics_enforced = False
        if metrics_auth_token.strip():
            unauth_metrics = await _get(client, f"{api_base}/metrics", req_headers)
            if unauth_metrics.status_code not in {401, 403}:
                raise RuntimeError(
                    f"Unauthenticated /metrics must fail closed (got {unauth_metrics.status_code})."
                )
            metrics_enforced = True
            auth_metrics = await _get(
                client,
                f"{api_base}/metrics",
                {**req_headers, "Authorization": f"Bearer {metrics_auth_token.strip()}"},
            )
            if auth_metrics.status_code != 200 or "http_requests_total" not in auth_metrics.text:
                raise RuntimeError(
                    f"Authenticated /metrics scrape failed (status={auth_metrics.status_code})."
                )

        if web_base_url and web_base_url.strip():
            web_health = await _get(
                client,
                f"{web_base_url.rstrip('/')}/api/health?deep=true",
                req_headers,
            )
            if web_health.status_code != 200:
                raise RuntimeError(f"Web /api/health?deep=true failed ({web_health.status_code}).")

        return CheckResult(
            name="smoke_endpoints",
            status=CheckStatus.PASS,
            detail="Verified live/ready/workers probes, correlation echo, metrics auth, and BFF.",
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
            details={"metrics_auth_enforced": metrics_enforced, "correlation_id": corr},
        )
    except Exception as exc:
        return CheckResult(
            name="smoke_endpoints",
            status=CheckStatus.FAIL,
            detail=_scrub_secret_values(str(exc), metrics_auth_token),
            duration_ms=round((time.monotonic() - started) * 1000.0, 2),
        )
    finally:
        if owns_client:
            await client.aclose()


async def _run_selected_checks(
    args: argparse.Namespace,
    *,
    settings: Settings | None = None,
) -> list[CheckResult]:
    resolved = settings or get_settings()
    selected = set(args.checks)
    if "all" in selected:
        selected = {"config", "s3", "stripe", "ses", "smoke"}

    results: list[CheckResult] = []
    if "config" in selected:
        t0 = time.monotonic()
        try:
            resolved.validate_production_integrations()
            results.append(
                CheckResult(
                    name="config",
                    status=CheckStatus.PASS,
                    detail=f"Validated startup integrations for APP_ENV={resolved.app_env}.",
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
            )
        except Exception as exc:
            results.append(
                CheckResult(
                    name="config",
                    status=CheckStatus.FAIL,
                    detail=redact_sensitive_text(str(exc)),
                    duration_ms=round((time.monotonic() - t0) * 1000.0, 2),
                )
            )
    if "s3" in selected:
        results.append(await verify_s3_storage(resolved))
    if "stripe" in selected:
        results.append(await verify_stripe_integration(resolved))
    if "ses" in selected:
        results.append(await verify_ses_integration(resolved))
    if "smoke" in selected:
        results.append(
            await verify_smoke_endpoints(
                api_base_url=args.api_url,
                web_base_url=args.web_url,
                metrics_auth_token=resolved.metrics_auth_token,
            )
        )
    return [replace(r, mandatory=is_mandatory_check(r.name, resolved)) for r in results]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Staging & production deployment readiness checks."
    )
    parser.add_argument(
        "--check",
        dest="checks",
        action="append",
        choices=("all", "config", "s3", "stripe", "ses", "smoke"),
        required=True,
    )
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--web-url", default="")
    args = parser.parse_args(argv)

    settings = get_settings()
    results = asyncio.run(_run_selected_checks(args, settings=settings))
    print(json.dumps([asdict(r) for r in results], indent=2))
    return evaluate_exit_code(results, settings)


if __name__ == "__main__":
    raise SystemExit(main())
