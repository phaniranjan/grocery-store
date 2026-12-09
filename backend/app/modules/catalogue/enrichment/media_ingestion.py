"""SSRF-hardened external product image downloader, license check, and binary verifier."""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from app.core.exceptions import ExternalServiceUnavailableError, ValidationDomainError
from app.modules.catalogue.storage import validate_and_sniff_image


@dataclass(frozen=True, slots=True)
class ValidatedExternalImage:
    """Verified binary product image ready for MediaStorageProvider persistence."""

    content: bytes
    content_type: str
    extension: str
    sha256_checksum: str
    size_bytes: int
    source_url: str
    source_license: str
    source_attribution: str
    original_filename: str | None


class ExternalImageDownloader(Protocol):
    """Contract for fetching and validating licensed external product images outside DB Tx."""

    async def download_and_validate(
        self,
        *,
        source_url: str,
        source_license: str | None,
        source_attribution: str | None,
    ) -> ValidatedExternalImage: ...


DnsResolver = Callable[[str, int], Awaitable[list[str]]]


async def _default_dns_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for _family, _type, _proto, _canonname, sockaddr in infos:
        ip_str = str(sockaddr[0])
        if ip_str not in ips:
            ips.append(ip_str)
    return ips


def _is_public_ip(raw_ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    return bool(
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


class SafeExternalImageDownloader:
    """Downloads external product images with SSRF, size-cap, license, and magic-byte checks."""

    def __init__(
        self,
        *,
        allowed_hosts: frozenset[str],
        allowed_licenses: frozenset[str],
        max_bytes: int = 5 * 1024 * 1024,
        timeout_seconds: float = 8.0,
        user_agent: str = "GroceryStorePlatform/1.0 (media-enrichment)",
        resolver_fn: DnsResolver = _default_dns_resolver,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._allowed_hosts = {h.strip().lower() for h in allowed_hosts if h.strip()}
        self._allowed_licenses = {lic.strip().lower() for lic in allowed_licenses if lic.strip()}
        self._max_bytes = max_bytes
        self._timeout_seconds = timeout_seconds
        self._user_agent = user_agent
        self._resolver_fn = resolver_fn
        self._client = client

    async def validate_url_and_license(
        self,
        *,
        source_url: str,
        source_license: str | None,
        source_attribution: str | None,
    ) -> tuple[str, str, str]:
        """Validate HTTPS, allowlisted host, DNS public IPs, license, and attribution."""
        cleaned_url = source_url.strip()
        parsed = urlsplit(cleaned_url)
        if parsed.scheme != "https":
            raise ValidationDomainError(
                "External image URL must use HTTPS.",
                code="UNSAFE_IMAGE_URL",
            )
        if parsed.username or parsed.password:
            raise ValidationDomainError(
                "External image URL must not contain credentials.",
                code="UNSAFE_IMAGE_URL",
            )
        host = (parsed.hostname or "").lower()
        if not host or host not in self._allowed_hosts:
            raise ValidationDomainError(
                "External image host is not allowlisted.",
                code="UNSAFE_IMAGE_HOST",
            )
        if parsed.port not in {None, 443}:
            raise ValidationDomainError(
                "External image URL port is not permitted.",
                code="UNSAFE_IMAGE_PORT",
            )

        clean_license = (source_license or "").strip().lower()
        clean_attribution = (source_attribution or "").strip()
        if (
            not clean_license
            or clean_license not in self._allowed_licenses
            or not clean_attribution
        ):
            raise ValidationDomainError(
                "External image lacks verified open license or attribution metadata.",
                code="UNLICENSED_EXTERNAL_IMAGE",
            )

        resolved_ips = await self._resolver_fn(host, parsed.port or 443)
        if not resolved_ips or not all(_is_public_ip(ip) for ip in resolved_ips):
            raise ValidationDomainError(
                "External image URL resolved to a non-public IP address.",
                code="SSRF_BLOCKED",
            )

        return cleaned_url, clean_license, clean_attribution

    async def download_and_validate(
        self,
        *,
        source_url: str,
        source_license: str | None,
        source_attribution: str | None,
    ) -> ValidatedExternalImage:
        """Fetch an allowlisted external image without DB locks and verify magic bytes."""
        cleaned_url, clean_license, clean_attribution = await self.validate_url_and_license(
            source_url=source_url,
            source_license=source_license,
            source_attribution=source_attribution,
        )

        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_seconds),
            follow_redirects=False,
        )
        try:
            try:
                async with client.stream(
                    "GET",
                    cleaned_url,
                    headers={"User-Agent": self._user_agent},
                    follow_redirects=False,
                ) as response:
                    if 300 <= response.status_code < 400:
                        raise ValidationDomainError(
                            "External image HTTP redirects are blocked for security.",
                            code="IMAGE_REDIRECT_BLOCKED",
                        )
                    if response.status_code != 200:
                        raise ExternalServiceUnavailableError(
                            f"External image fetch failed with status {response.status_code}."
                        )

                    content_length = response.headers.get("Content-Length")
                    if content_length:
                        try:
                            if int(content_length) > self._max_bytes:
                                raise ValidationDomainError(
                                    f"External image exceeds maximum size of "
                                    f"{self._max_bytes} bytes.",
                                    code="IMAGE_TOO_LARGE",
                                )
                        except ValueError:
                            pass

                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > self._max_bytes:
                            raise ValidationDomainError(
                                f"External image exceeds maximum size of {self._max_bytes} bytes.",
                                code="IMAGE_TOO_LARGE",
                            )
                        chunks.append(chunk)

                    declared_type = response.headers.get("Content-Type")
                    raw_bytes = b"".join(chunks)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise ExternalServiceUnavailableError(
                    "External image download timed out or failed."
                ) from exc
        finally:
            if owns_client:
                await client.aclose()

        filename = urlsplit(cleaned_url).path.rsplit("/", 1)[-1] or None
        validated = validate_and_sniff_image(
            data=raw_bytes,
            filename=filename,
            declared_content_type=declared_type,
            max_bytes=self._max_bytes,
        )
        return ValidatedExternalImage(
            content=raw_bytes,
            content_type=validated.content_type,
            extension=validated.extension,
            sha256_checksum=validated.sha256_checksum,
            size_bytes=len(raw_bytes),
            source_url=cleaned_url,
            source_license=clean_license,
            source_attribution=clean_attribution,
            original_filename=validated.original_filename,
        )
