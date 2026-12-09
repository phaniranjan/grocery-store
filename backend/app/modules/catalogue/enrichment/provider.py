"""External catalogue provider interface and Open Food Facts HTTP client."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

import httpx

from app.core.exceptions import ExternalServiceUnavailableError
from app.modules.auth.rate_limiter import RateLimiter
from app.modules.catalogue.enrichment.barcode import normalize_and_validate_barcode
from app.modules.catalogue.enrichment.models_domain import (
    DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
    DEFAULT_ALLOWED_IMAGE_LICENSES,
    OFF_PROVIDER_NAME,
    ExternalCatalogueProduct,
)
from app.modules.catalogue.enrichment.normalizer import normalize_openfoodfacts_product

_ALLOWLISTED_RAW_KEYS = (
    "code",
    "product_name",
    "product_name_en",
    "brands",
    "generic_name",
    "generic_name_en",
    "ingredients_text",
    "ingredients_text_en",
    "allergens",
    "allergens_tags",
    "labels_tags",
    "countries",
    "countries_tags",
    "origins_tags",
    "manufacturing_places",
    "nutrition_data_per",
    "serving_size",
    "nutriments",
    "image_front_url",
    "image_url",
    "image_license",
    "images_license",
    "image_attribution",
    "attribution",
)
_DEFAULT_MAX_RESPONSE_BYTES = 512 * 1024
_DEFAULT_FIELDS_QUERY = ",".join(_ALLOWLISTED_RAW_KEYS)


class ProviderLookupOutcome(StrEnum):
    """Result classification for an external barcode lookup."""

    FOUND = "FOUND"
    NOT_FOUND = "NOT_FOUND"


@dataclass(frozen=True, slots=True)
class ProviderLookupResult:
    """Normalized provider response plus bounded, sanitized snapshot."""

    outcome: ProviderLookupOutcome
    product: ExternalCatalogueProduct | None = None
    sanitized_raw_snapshot: dict[str, Any] | None = None


class CatalogueEnrichmentProvider(Protocol):
    """Abstraction isolating external product lookup providers from enrichment domain services."""

    @property
    def provider_name(self) -> str: ...

    async def fetch_by_barcode(
        self,
        barcode: str,
        *,
        actor_key: str | None = None,
    ) -> ProviderLookupResult: ...


def sanitize_openfoodfacts_snapshot(raw_product: dict[str, Any]) -> dict[str, Any]:
    """Strip contributor/PII fields and retain only allowlisted non-personal product fields."""
    snapshot: dict[str, Any] = {}
    for key in _ALLOWLISTED_RAW_KEYS:
        if key in raw_product and raw_product[key] is not None:
            snapshot[key] = raw_product[key]
    return snapshot


def _parse_retry_after_seconds(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        seconds = float(header_value.strip())
    except ValueError:
        return None
    return max(0.0, min(seconds, 30.0))


class OpenFoodFactsProvider:
    """Open Food Facts Read API v2 provider with timeouts, retries, and rate-limit guards."""

    def __init__(
        self,
        *,
        base_url: str = "https://world.openfoodfacts.org",
        user_agent: str = "GroceryStorePlatform/1.0 (catalogue-enrichment)",
        timeout_seconds: float = 8.0,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.5,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        allow_external_images: bool = False,
        allowed_image_hosts: frozenset[str] = DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
        allowed_image_licenses: frozenset[str] = DEFAULT_ALLOWED_IMAGE_LICENSES,
        rate_limiter: RateLimiter | None = None,
        client: httpx.AsyncClient | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._user_agent = user_agent
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._base_backoff_seconds = base_backoff_seconds
        self._max_response_bytes = max_response_bytes
        self._allow_external_images = allow_external_images
        self._allowed_image_hosts = allowed_image_hosts
        self._allowed_image_licenses = allowed_image_licenses
        self._rate_limiter = rate_limiter
        self._client = client
        self._sleep_fn = sleep_fn

    @property
    def provider_name(self) -> str:
        return OFF_PROVIDER_NAME

    async def fetch_by_barcode(
        self,
        barcode: str,
        *,
        actor_key: str | None = None,
    ) -> ProviderLookupResult:
        """Fetch product metadata by validated EAN/UPC barcode from Open Food Facts."""
        normalized_barcode = normalize_and_validate_barcode(barcode).normalized

        if self._rate_limiter is not None:
            keys = [f"enrichment:provider:{self.provider_name}"]
            if actor_key:
                keys.append(f"enrichment:actor:{actor_key}")
            await self._rate_limiter.check_and_consume(keys)

        url = f"{self._base_url}/api/v2/product/{normalized_barcode}.json"
        params = {"fields": _DEFAULT_FIELDS_QUERY}
        headers = {"User-Agent": self._user_agent, "Accept": "application/json"}

        raw_bytes = await self._request_with_retries(url=url, params=params, headers=headers)
        if raw_bytes is None:
            return ProviderLookupResult(outcome=ProviderLookupOutcome.NOT_FOUND)

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ExternalServiceUnavailableError(
                "External catalogue provider returned malformed JSON."
            ) from exc

        if not isinstance(payload, dict):
            raise ExternalServiceUnavailableError(
                "External catalogue provider returned an unexpected response structure."
            )

        if payload.get("status") == 0:
            return ProviderLookupResult(outcome=ProviderLookupOutcome.NOT_FOUND)

        raw_product = payload.get("product")
        if not isinstance(raw_product, dict):
            raise ExternalServiceUnavailableError(
                "External catalogue provider response is missing product payload."
            )

        sanitized = sanitize_openfoodfacts_snapshot(raw_product)
        normalized = normalize_openfoodfacts_product(
            raw_product=sanitized,
            requested_barcode=normalized_barcode,
            allow_external_images=self._allow_external_images,
            allowed_image_hosts=self._allowed_image_hosts,
            allowed_image_licenses=self._allowed_image_licenses,
        )
        return ProviderLookupResult(
            outcome=ProviderLookupOutcome.FOUND,
            product=normalized,
            sanitized_raw_snapshot=sanitized,
        )

    async def _request_with_retries(
        self,
        *,
        url: str,
        params: dict[str, str],
        headers: dict[str, str],
    ) -> bytes | None:
        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
            follow_redirects=False,
        )
        try:
            for attempt in range(self._max_retries + 1):
                try:
                    async with client.stream(
                        "GET", url, params=params, headers=headers
                    ) as response:
                        if response.status_code == 404:
                            return None

                        if response.status_code in {429, 500, 502, 503, 504}:
                            if attempt < self._max_retries:
                                retry_after = _parse_retry_after_seconds(
                                    response.headers.get("Retry-After")
                                )
                                delay = (
                                    retry_after
                                    if retry_after is not None
                                    else self._base_backoff_seconds * (2**attempt)
                                )
                                await self._sleep_fn(delay)
                                continue
                            raise ExternalServiceUnavailableError(
                                "External catalogue provider is temporarily unavailable."
                            )

                        if response.status_code >= 400:
                            raise ExternalServiceUnavailableError(
                                f"External catalogue provider returned status "
                                f"{response.status_code}."
                            )

                        content_length = response.headers.get("Content-Length")
                        if content_length:
                            try:
                                if int(content_length) > self._max_response_bytes:
                                    raise ExternalServiceUnavailableError(
                                        "External catalogue provider response exceeded "
                                        "maximum size."
                                    )
                            except ValueError:
                                pass

                        chunks: list[bytes] = []
                        total_bytes = 0
                        async for chunk in response.aiter_bytes():
                            total_bytes += len(chunk)
                            if total_bytes > self._max_response_bytes:
                                raise ExternalServiceUnavailableError(
                                    "External catalogue provider response exceeded maximum size."
                                )
                            chunks.append(chunk)
                        return b"".join(chunks)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if attempt < self._max_retries:
                        await self._sleep_fn(self._base_backoff_seconds * (2**attempt))
                        continue
                    raise ExternalServiceUnavailableError(
                        "External catalogue provider timed out or was unreachable."
                    ) from exc

            raise ExternalServiceUnavailableError("External catalogue provider request failed.")
        finally:
            if owns_client:
                await client.aclose()
