"""SSRF-hardened external product image downloader, license check, and binary verifier."""

import asyncio
import ipaddress
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpcore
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


class _PinnedPublicIpNetworkBackend(httpcore.AsyncNetworkBackend):
    """Connects TCP sockets strictly to pre-validated public IPs while keeping SNI hostname."""

    def __init__(
        self,
        *,
        pinned_targets: dict[tuple[str, int], str],
        delegate: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._pinned_targets = {
            (host.lower(), port): ip for (host, port), ip in pinned_targets.items()
        }
        self._delegate = delegate or httpcore.AsyncNetworkBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109
        local_address: str | None = None,
        socket_options: object = None,
    ) -> httpcore.AsyncNetworkStream:
        pinned_ip = self._pinned_targets.get((host.lower(), port))
        if pinned_ip is None or not _is_public_ip(pinned_ip):
            raise OSError(f"Refused unpinned or non-public TCP target {host}:{port}.")
        return await self._delegate.connect_tcp(
            pinned_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,  # type: ignore[arg-type]
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109
        socket_options: object = None,
    ) -> httpcore.AsyncNetworkStream:
        _ = (path, timeout, socket_options)
        raise OSError("Unix domain sockets are prohibited for external media downloads.")

    async def sleep(self, seconds: float) -> None:
        await self._delegate.sleep(seconds)


class _CoreResponseByteStream(httpx.AsyncByteStream):
    def __init__(self, core_response: httpcore.Response) -> None:
        self._core_response = core_response

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._core_response.aiter_stream():
            yield chunk

    async def aclose(self) -> None:
        await self._core_response.aclose()


class _PinnedPublicIpTransport(httpx.AsyncBaseTransport):
    """HTTP transport binding outbound sockets to DNS-validated IPs without proxies or redirects."""

    def __init__(
        self,
        *,
        pinned_targets: dict[tuple[str, int], str],
        delegate: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=True, trust_env=False),
            max_connections=2,
            max_keepalive_connections=0,
            network_backend=_PinnedPublicIpNetworkBackend(
                pinned_targets=pinned_targets,
                delegate=delegate,
            ),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        core_req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            core_resp = await self._pool.handle_async_request(core_req)
        except httpcore.TimeoutException as exc:
            raise httpx.TimeoutException(str(exc), request=request) from exc
        except (
            httpcore.NetworkError,
            httpcore.RemoteProtocolError,
            httpcore.LocalProtocolError,
            httpcore.UnsupportedProtocol,
            OSError,
        ) as exc:
            raise httpx.TransportError(str(exc), request=request) from exc

        return httpx.Response(
            status_code=core_resp.status,
            headers=core_resp.headers,
            stream=_CoreResponseByteStream(core_resp),
            extensions=core_resp.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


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
        network_backend: httpcore.AsyncNetworkBackend | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._allowed_hosts = {h.strip().lower() for h in allowed_hosts if h.strip()}
        self._allowed_licenses = {lic.strip().lower() for lic in allowed_licenses if lic.strip()}
        self._max_bytes = max_bytes
        self._timeout_seconds = timeout_seconds
        self._user_agent = user_agent
        self._resolver_fn = resolver_fn
        self._network_backend = network_backend
        self._client = client

    async def _validate_url_license_and_ips(
        self,
        *,
        source_url: str,
        source_license: str | None,
        source_attribution: str | None,
    ) -> tuple[str, str, int, str, str, list[str]]:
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
        port = parsed.port or 443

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

        resolved_ips = await self._resolver_fn(host, port)
        if not resolved_ips or not all(_is_public_ip(ip) for ip in resolved_ips):
            raise ValidationDomainError(
                "External image URL resolved to a non-public IP address.",
                code="SSRF_BLOCKED",
            )

        return cleaned_url, host, port, clean_license, clean_attribution, resolved_ips

    async def validate_url_and_license(
        self,
        *,
        source_url: str,
        source_license: str | None,
        source_attribution: str | None,
    ) -> tuple[str, str, str]:
        """Validate HTTPS, allowlisted host, DNS public IPs, license, and attribution."""
        (
            cleaned_url,
            _host,
            _port,
            clean_license,
            clean_attribution,
            _ips,
        ) = await self._validate_url_license_and_ips(
            source_url=source_url,
            source_license=source_license,
            source_attribution=source_attribution,
        )
        return cleaned_url, clean_license, clean_attribution

    async def download_and_validate(
        self,
        *,
        source_url: str,
        source_license: str | None,
        source_attribution: str | None,
    ) -> ValidatedExternalImage:
        """Fetch an allowlisted external image using IP-pinned TCP without DB locks."""
        (
            cleaned_url,
            host,
            port,
            clean_license,
            clean_attribution,
            resolved_ips,
        ) = await self._validate_url_license_and_ips(
            source_url=source_url,
            source_license=source_license,
            source_attribution=source_attribution,
        )

        owns_client = self._client is None
        client = self._client or httpx.AsyncClient(
            transport=_PinnedPublicIpTransport(
                pinned_targets={(host, port): resolved_ips[0]},
                delegate=self._network_backend,
            ),
            timeout=httpx.Timeout(self._timeout_seconds),
            follow_redirects=False,
            trust_env=False,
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
