import hashlib
import logging
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid4

import httpx

from app.core.aws_sigv4 import canonicalize_query_params, sign_aws_v4
from app.core.exceptions import ExternalServiceUnavailableError, ValidationDomainError

logger = logging.getLogger(__name__)

_ALLOWED_STORAGE_KEY_RE = re.compile(
    r"^products/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/[0-9a-f]{32}\.(jpg|png|webp)$"
)
_S3_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_S3_REGION_RE = re.compile(r"^[a-z0-9-]{2,32}$")
_S3_KEY_PREFIX_RE = re.compile(r"^[A-Za-z0-9._/-]{1,128}$")
_MAX_S3_LIST_XML_BYTES = 4 * 1024 * 1024


class MediaStorageError(ExternalServiceUnavailableError):
    """Raised when persistent or remote media storage operations fail."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


_ALLOWED_DECLARED_MIME_TYPES = frozenset(
    {
        "",
        "application/octet-stream",
        "image/jpeg",
        "image/jpg",
        "image/pjpeg",
        "image/png",
        "image/webp",
    }
)


@dataclass(frozen=True, slots=True)
class ValidatedImageUpload:
    """Validated binary image upload derived from file magic bytes."""

    content: bytes
    content_type: str
    extension: str
    sha256_checksum: str
    original_filename: str | None


@dataclass(frozen=True, slots=True)
class StoredMediaObject:
    """Result returned by a MediaStorageProvider after persisting an image binary."""

    provider: str
    storage_key: str
    content_type: str
    size_bytes: int
    sha256_checksum: str
    public_url: str


@dataclass(frozen=True, slots=True)
class RetrievedMediaObject:
    """Binary payload loaded from a MediaStorageProvider."""

    storage_key: str
    content: bytes
    content_type: str | None = None


@dataclass(frozen=True, slots=True)
class MediaObjectScanPage:
    """Bounded cursor-paginated listing of canonical object keys for orphan evaluation."""

    keys: tuple[str, ...]
    next_cursor: str | None
    has_more: bool
    last_scanned_key: str | None = None


class MediaStorageProvider(Protocol):
    """Provider-independent interface for storing, retrieving, and deleting media objects.

    Implementations may store objects locally on disk (dev/CI) or issue/proxy calls
    to an S3-compatible object store in staging and production.
    """

    @property
    def provider_name(self) -> str: ...

    @property
    def is_persistent(self) -> bool: ...

    @property
    def supports_lifecycle_cleanup(self) -> bool: ...

    def build_public_url(self, storage_key: str) -> str: ...

    async def put_bytes(
        self,
        *,
        storage_key: str,
        data: bytes,
        content_type: str,
    ) -> StoredMediaObject: ...

    async def get_bytes(self, storage_key: str) -> RetrievedMediaObject | None: ...

    async def object_exists(self, storage_key: str) -> bool: ...

    async def delete_object(self, storage_key: str) -> None: ...

    async def list_objects_older_than(self, *, cutoff: datetime, limit: int = 500) -> list[str]: ...

    async def scan_objects_older_than(
        self,
        *,
        cutoff: datetime,
        limit: int = 500,
        start_after: str | None = None,
    ) -> MediaObjectScanPage: ...


def sanitize_original_filename(filename: str | None) -> str | None:
    """Return a safe printable filename basename for metadata storage only."""
    if not filename:
        return None
    basename = Path(filename).name
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", "", basename).strip()
    if not cleaned:
        return None
    return cleaned[:255]


def generate_product_image_storage_key(product_id: UUID, extension: str) -> str:
    """Generate an unpredictable safe storage key for a product image."""
    clean_ext = extension.lower().lstrip(".")
    if clean_ext not in {"jpg", "png", "webp"}:
        raise ValidationDomainError(
            "Unsupported image extension.",
            code="UNSUPPORTED_IMAGE_FORMAT",
        )
    return f"products/{product_id}/{uuid4().hex}.{clean_ext}"


def validate_storage_key(storage_key: str) -> str:
    """Verify storage_key matches the canonical safe product media format."""
    cleaned = storage_key.strip().lstrip("/")
    if not _ALLOWED_STORAGE_KEY_RE.fullmatch(cleaned):
        raise ValidationDomainError(
            "Invalid media storage key.",
            code="INVALID_MEDIA_KEY",
        )
    return cleaned


def validate_and_sniff_image(
    data: bytes,
    *,
    filename: str | None = None,
    declared_content_type: str | None = None,
    max_bytes: int = 5 * 1024 * 1024,
) -> ValidatedImageUpload:
    """Validate uploaded image size, declared MIME type, and actual binary magic bytes."""
    if len(data) == 0:
        raise ValidationDomainError(
            "Uploaded image file must not be empty.",
            code="EMPTY_IMAGE_FILE",
        )
    if len(data) > max_bytes:
        raise ValidationDomainError(
            f"Uploaded image exceeds maximum size of {max_bytes // (1024 * 1024)} MiB.",
            code="IMAGE_TOO_LARGE",
        )

    normalized_declared = (declared_content_type or "").split(";", 1)[0].strip().lower()
    if normalized_declared not in _ALLOWED_DECLARED_MIME_TYPES:
        raise ValidationDomainError(
            "Only JPEG, PNG, and WebP images are supported.",
            code="UNSUPPORTED_IMAGE_FORMAT",
        )

    sniffed_type: str | None = None
    sniffed_ext: str | None = None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        sniffed_type, sniffed_ext = "image/png", "png"
    elif data.startswith(b"\xff\xd8\xff"):
        sniffed_type, sniffed_ext = "image/jpeg", "jpg"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        sniffed_type, sniffed_ext = "image/webp", "webp"

    if sniffed_type is None or sniffed_ext is None:
        raise ValidationDomainError(
            "File content is not a valid JPEG, PNG, or WebP image.",
            code="UNSUPPORTED_IMAGE_FORMAT",
        )

    if normalized_declared not in {"", "application/octet-stream"}:
        expected_variants = (
            {"image/jpeg", "image/jpg", "image/pjpeg"}
            if sniffed_type == "image/jpeg"
            else {sniffed_type}
        )
        if normalized_declared not in expected_variants:
            raise ValidationDomainError(
                "Declared Content-Type does not match actual image file signature.",
                code="UNSUPPORTED_IMAGE_FORMAT",
            )

    digest = hashlib.sha256(data).hexdigest()
    return ValidatedImageUpload(
        content=data,
        content_type=sniffed_type,
        extension=sniffed_ext,
        sha256_checksum=digest,
        original_filename=sanitize_original_filename(filename),
    )


class LocalMediaStorageProvider:
    """Local filesystem MediaStorageProvider for isolated development and CI E2E runs."""

    provider_name = "local"
    is_persistent = False
    supports_lifecycle_cleanup = True

    def __init__(self, root_dir: Path | str | None = None) -> None:
        base = (
            Path(root_dir)
            if root_dir is not None and str(root_dir).strip()
            else Path(tempfile.gettempdir()) / "grocery-store-media"
        )
        self._root_dir = base.resolve()

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    def _resolve_target_path(self, storage_key: str) -> Path:
        safe_key = validate_storage_key(storage_key)
        target = (self._root_dir / safe_key).resolve()
        if not target.is_relative_to(self._root_dir):
            raise ValidationDomainError("Invalid media storage path.", code="INVALID_MEDIA_KEY")
        return target

    def build_public_url(self, storage_key: str) -> str:
        safe_key = validate_storage_key(storage_key)
        return f"/api/media/{safe_key}"

    async def put_bytes(
        self,
        *,
        storage_key: str,
        data: bytes,
        content_type: str,
    ) -> StoredMediaObject:
        safe_key = validate_storage_key(storage_key)
        target = self._resolve_target_path(safe_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            tmp_path.write_bytes(data)
            os.replace(tmp_path, target)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

        digest = hashlib.sha256(data).hexdigest()
        return StoredMediaObject(
            provider=self.provider_name,
            storage_key=safe_key,
            content_type=content_type,
            size_bytes=len(data),
            sha256_checksum=digest,
            public_url=self.build_public_url(safe_key),
        )

    async def get_bytes(self, storage_key: str) -> RetrievedMediaObject | None:
        target = self._resolve_target_path(storage_key)
        if not target.is_file():
            return None
        return RetrievedMediaObject(storage_key=storage_key, content=target.read_bytes())

    async def object_exists(self, storage_key: str) -> bool:
        target = self._resolve_target_path(storage_key)
        return target.is_file()

    async def delete_object(self, storage_key: str) -> None:
        target = self._resolve_target_path(storage_key)
        target.unlink(missing_ok=True)

    async def list_objects_older_than(self, *, cutoff: datetime, limit: int = 500) -> list[str]:
        page = await self.scan_objects_older_than(cutoff=cutoff, limit=limit)
        return list(page.keys)

    async def scan_objects_older_than(
        self,
        *,
        cutoff: datetime,
        limit: int = 500,
        start_after: str | None = None,
    ) -> MediaObjectScanPage:
        if limit < 1:
            return MediaObjectScanPage(
                keys=(),
                next_cursor=start_after,
                has_more=False,
                last_scanned_key=start_after,
            )
        products_root = self._root_dir / "products"
        if not products_root.is_dir():
            return MediaObjectScanPage(
                keys=(),
                next_cursor=None,
                has_more=False,
                last_scanned_key=None,
            )

        cutoff_ts = cutoff.astimezone(UTC).timestamp()
        normalized_start_after: str | None = None
        if start_after is not None and start_after.strip():
            normalized_start_after = validate_storage_key(start_after)

        candidates: list[tuple[str, float]] = []
        for path in products_root.rglob("*"):
            if not path.is_file() or path.name.startswith("."):
                continue
            try:
                rel_key = path.relative_to(self._root_dir).as_posix()
                validate_storage_key(rel_key)
                stat_result = path.stat()
            except (ValidationDomainError, OSError):
                continue
            if normalized_start_after is None or rel_key > normalized_start_after:
                candidates.append((rel_key, stat_result.st_mtime))

        candidates.sort(key=lambda item: item[0])
        stale_keys: list[str] = []
        for idx, (rel_key, mtime) in enumerate(candidates):
            if mtime < cutoff_ts:
                stale_keys.append(rel_key)
                if len(stale_keys) >= limit:
                    has_more = idx + 1 < len(candidates)
                    return MediaObjectScanPage(
                        keys=tuple(stale_keys),
                        next_cursor=rel_key if has_more else None,
                        has_more=has_more,
                        last_scanned_key=rel_key,
                    )

        return MediaObjectScanPage(
            keys=tuple(stale_keys),
            next_cursor=None,
            has_more=False,
            last_scanned_key=candidates[-1][0] if candidates else normalized_start_after,
        )


def normalize_s3_key_prefix(raw_prefix: str | None) -> str:
    """Normalize optional S3 key prefix while rejecting path traversal and unsafe chars."""
    if raw_prefix is None:
        return ""
    cleaned = raw_prefix.strip().strip("/")
    if not cleaned:
        return ""
    if ".." in cleaned.split("/") or not _S3_KEY_PREFIX_RE.fullmatch(cleaned):
        raise ValidationDomainError(
            "Invalid S3 media key prefix.",
            code="INVALID_MEDIA_KEY_PREFIX",
        )
    return "/".join(part for part in cleaned.split("/") if part)


def _validate_http_url(raw_url: str, *, label: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
    ):
        raise ValueError(f"{label} must be a valid HTTP/HTTPS URL without embedded credentials.")
    if parsed.query or parsed.fragment:
        raise ValueError(f"{label} must not include query parameters or fragments.")
    return cleaned


def _parse_s3_last_modified(raw_ts: str) -> datetime | None:
    cleaned = raw_ts.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


class S3MediaStorageProvider:
    """S3-compatible persistent MediaStorageProvider authenticated via AWS SigV4 over httpx."""

    provider_name = "s3"
    is_persistent = True

    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        access_key_id: str,
        secret_access_key: str,
        endpoint_url: str | None = None,
        key_prefix: str = "",
        public_base_url: str | None = None,
        force_path_style: bool | None = None,
        timeout_seconds: float = 10.0,
        supports_lifecycle_cleanup: bool = True,
        http_client: httpx.AsyncClient | None = None,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        clean_bucket = bucket.strip()
        if not clean_bucket or not _S3_BUCKET_RE.fullmatch(clean_bucket) or ".." in clean_bucket:
            raise ValueError("S3 bucket name is invalid or missing.")
        clean_region = region.strip()
        if not clean_region or not _S3_REGION_RE.fullmatch(clean_region):
            raise ValueError("S3 region is invalid or missing.")
        clean_access = access_key_id.strip()
        clean_secret = secret_access_key.strip()
        if not clean_access or not clean_secret:
            raise ValueError("S3 access_key_id and secret_access_key must both be provided.")
        if timeout_seconds <= 0:
            raise ValueError("S3 timeout_seconds must be positive.")

        self._bucket = clean_bucket
        self._region = clean_region
        self._access_key_id = clean_access
        self._secret_access_key = clean_secret
        self._key_prefix = normalize_s3_key_prefix(key_prefix)
        self._endpoint_url = (
            _validate_http_url(endpoint_url, label="MEDIA_S3_ENDPOINT_URL")
            if endpoint_url and endpoint_url.strip()
            else None
        )
        self._public_base_url = (
            _validate_http_url(public_base_url, label="MEDIA_S3_PUBLIC_BASE_URL")
            if public_base_url and public_base_url.strip()
            else None
        )
        self._force_path_style = (
            force_path_style if force_path_style is not None else self._endpoint_url is not None
        )
        self._timeout_seconds = timeout_seconds
        self._supports_lifecycle_cleanup = supports_lifecycle_cleanup
        self._http_client = http_client
        self._now_fn = now_fn

    def __repr__(self) -> str:
        return (
            f"S3MediaStorageProvider(bucket={self._bucket!r}, region={self._region!r}, "
            f"key_prefix={self._key_prefix!r}, endpoint_url={self._endpoint_url!r})"
        )

    @property
    def supports_lifecycle_cleanup(self) -> bool:
        return self._supports_lifecycle_cleanup

    @property
    def bucket(self) -> str:
        return self._bucket

    @property
    def key_prefix(self) -> str:
        return self._key_prefix

    def _to_object_key(self, storage_key: str) -> tuple[str, str]:
        safe_key = validate_storage_key(storage_key)
        object_key = f"{self._key_prefix}/{safe_key}" if self._key_prefix else safe_key
        return safe_key, object_key

    def _from_object_key(self, raw_key: str) -> str | None:
        cleaned = raw_key.lstrip("/")
        if self._key_prefix:
            expected_prefix = f"{self._key_prefix}/"
            if not cleaned.startswith(expected_prefix):
                return None
            cleaned = cleaned[len(expected_prefix) :]
        try:
            return validate_storage_key(cleaned)
        except ValidationDomainError:
            return None

    def _build_request_target(
        self,
        *,
        object_key: str = "",
        query_params: dict[str, str] | None = None,
    ) -> tuple[str, str, str]:
        """Return (url, host_header, sign_path) for virtual-hosted or path-style S3."""
        if self._endpoint_url is not None:
            parsed = urlsplit(self._endpoint_url)
            base_path = parsed.path.rstrip("/")
            netloc = parsed.netloc
            if self._force_path_style:
                raw_path = (
                    f"{base_path}/{self._bucket}/{object_key}"
                    if object_key
                    else f"{base_path}/{self._bucket}"
                )
                host = netloc
            else:
                host = f"{self._bucket}.{netloc}"
                raw_path = f"{base_path}/{object_key}" if object_key else (base_path or "/")
            scheme = parsed.scheme
        else:
            if self._force_path_style:
                host = f"s3.{self._region}.amazonaws.com"
                raw_path = f"/{self._bucket}/{object_key}" if object_key else f"/{self._bucket}"
            else:
                host = f"{self._bucket}.s3.{self._region}.amazonaws.com"
                raw_path = f"/{object_key}" if object_key else "/"
            scheme = "https"

        encoded_path = quote(raw_path, safe="/-_.~")
        canonical_query = canonicalize_query_params(query_params)
        url = f"{scheme}://{host}{encoded_path}"
        if canonical_query:
            url = f"{url}?{canonical_query}"
        return url, host, raw_path

    def build_public_url(self, storage_key: str) -> str:
        safe_key, object_key = self._to_object_key(storage_key)
        if self._public_base_url is not None:
            return f"{self._public_base_url}/{object_key}"
        return f"/api/media/{safe_key}"

    async def _send_signed_request(
        self,
        *,
        method: str,
        object_key: str = "",
        query_params: dict[str, str] | None = None,
        body: bytes = b"",
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        url, host, sign_path = self._build_request_target(
            object_key=object_key,
            query_params=query_params,
        )
        signed_headers = sign_aws_v4(
            method=method,
            host=host,
            path=sign_path,
            body=body,
            region=self._region,
            service="s3",
            access_key_id=self._access_key_id,
            secret_access_key=self._secret_access_key,
            now=self._now_fn(),
            query_params=query_params,
            extra_headers=extra_headers,
        )
        try:
            if self._http_client is not None:
                return await self._http_client.request(
                    method,
                    url,
                    content=body if body else None,
                    headers=signed_headers,
                    follow_redirects=False,
                )
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self._timeout_seconds),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                return await client.request(
                    method,
                    url,
                    content=body if body else None,
                    headers=signed_headers,
                )
        except httpx.HTTPError as exc:
            logger.warning(
                "catalogue.media.s3_transport_error",
                extra={"method": method, "bucket": self._bucket, "error_type": type(exc).__name__},
            )
            raise MediaStorageError("Persistent media storage service is unavailable.") from exc

    async def put_bytes(
        self,
        *,
        storage_key: str,
        data: bytes,
        content_type: str,
    ) -> StoredMediaObject:
        safe_key, object_key = self._to_object_key(storage_key)
        response = await self._send_signed_request(
            method="PUT",
            object_key=object_key,
            body=data,
            extra_headers={
                "Content-Type": content_type,
                "Cache-Control": "public, max-age=31536000, immutable",
            },
        )
        if not (200 <= response.status_code < 300):
            logger.warning(
                "catalogue.media.s3_put_failed",
                extra={"bucket": self._bucket, "status_code": response.status_code},
            )
            raise MediaStorageError(
                f"Persistent media upload failed with status {response.status_code}."
            )
        digest = hashlib.sha256(data).hexdigest()
        return StoredMediaObject(
            provider=self.provider_name,
            storage_key=safe_key,
            content_type=content_type,
            size_bytes=len(data),
            sha256_checksum=digest,
            public_url=self.build_public_url(safe_key),
        )

    async def get_bytes(self, storage_key: str) -> RetrievedMediaObject | None:
        safe_key, object_key = self._to_object_key(storage_key)
        response = await self._send_signed_request(method="GET", object_key=object_key)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise MediaStorageError(
                f"Persistent media fetch failed with status {response.status_code}."
            )
        content_type = response.headers.get("Content-Type")
        return RetrievedMediaObject(
            storage_key=safe_key,
            content=response.content,
            content_type=content_type,
        )

    async def object_exists(self, storage_key: str) -> bool:
        _safe_key, object_key = self._to_object_key(storage_key)
        response = await self._send_signed_request(method="HEAD", object_key=object_key)
        if response.status_code == 404:
            return False
        if response.status_code == 200:
            return True
        raise MediaStorageError(
            f"Persistent media existence check failed with status {response.status_code}."
        )

    async def delete_object(self, storage_key: str) -> None:
        _safe_key, object_key = self._to_object_key(storage_key)
        response = await self._send_signed_request(method="DELETE", object_key=object_key)
        if response.status_code in {200, 202, 204, 404}:
            return None
        raise MediaStorageError(
            f"Persistent media deletion failed with status {response.status_code}."
        )

    async def list_objects_older_than(self, *, cutoff: datetime, limit: int = 500) -> list[str]:
        page = await self.scan_objects_older_than(cutoff=cutoff, limit=limit)
        return list(page.keys)

    async def scan_objects_older_than(
        self,
        *,
        cutoff: datetime,
        limit: int = 500,
        start_after: str | None = None,
    ) -> MediaObjectScanPage:
        if not self._supports_lifecycle_cleanup:
            raise MediaStorageError(
                "Configured S3 storage provider does not have lifecycle listing enabled."
            )
        if limit < 1:
            return MediaObjectScanPage(
                keys=(),
                next_cursor=start_after,
                has_more=False,
                last_scanned_key=start_after,
            )

        cutoff_utc = cutoff.astimezone(UTC)
        list_prefix = f"{self._key_prefix}/products/" if self._key_prefix else "products/"
        s3_start_after: str | None = None
        if start_after is not None and start_after.strip():
            _, s3_start_after = self._to_object_key(start_after)

        stale_keys: list[str] = []
        continuation_token: str | None = None
        last_seen_canonical_key: str | None = None
        max_pages_per_pass = 25

        for _page_num in range(max_pages_per_pass):
            params: dict[str, str] = {
                "list-type": "2",
                "prefix": list_prefix,
                "max-keys": str(min(1000, max(limit, 1))),
            }
            if continuation_token is not None:
                params["continuation-token"] = continuation_token
            elif s3_start_after is not None:
                params["start-after"] = s3_start_after

            response = await self._send_signed_request(method="GET", query_params=params)
            if response.status_code != 200:
                raise MediaStorageError(
                    f"Persistent media listing failed with status {response.status_code}."
                )
            if len(response.content) > _MAX_S3_LIST_XML_BYTES:
                raise MediaStorageError("S3 listing response exceeded maximum XML payload cap.")

            try:
                root = ET.fromstring(response.content)
            except ET.ParseError as exc:
                raise MediaStorageError("Unable to parse S3 ListObjectsV2 XML response.") from exc

            contents_items: list[tuple[str, datetime]] = []
            for elem in root.iter():
                if elem.tag.rsplit("}", 1)[-1] != "Contents":
                    continue
                raw_key: str | None = None
                raw_modified: str | None = None
                for child in elem:
                    local_name = child.tag.rsplit("}", 1)[-1]
                    if local_name == "Key":
                        raw_key = child.text
                    elif local_name == "LastModified":
                        raw_modified = child.text
                if not raw_key or not raw_modified:
                    continue
                canonical_key = self._from_object_key(raw_key)
                modified_at = _parse_s3_last_modified(raw_modified)
                if canonical_key is None or modified_at is None:
                    continue
                contents_items.append((canonical_key, modified_at))

            is_truncated = False
            next_token: str | None = None
            for elem in root.iter():
                local_name = elem.tag.rsplit("}", 1)[-1]
                if local_name == "IsTruncated" and elem.text:
                    is_truncated = elem.text.strip().lower() == "true"
                elif local_name == "NextContinuationToken" and elem.text:
                    next_token = elem.text.strip()

            for idx, (canonical_key, modified_at) in enumerate(contents_items):
                last_seen_canonical_key = canonical_key
                if modified_at < cutoff_utc:
                    stale_keys.append(canonical_key)
                    if len(stale_keys) >= limit:
                        has_remaining_in_page = idx + 1 < len(contents_items)
                        has_more = has_remaining_in_page or (is_truncated and bool(next_token))
                        return MediaObjectScanPage(
                            keys=tuple(stale_keys),
                            next_cursor=canonical_key if has_more else None,
                            has_more=has_more,
                            last_scanned_key=canonical_key,
                        )

            if not is_truncated or not next_token:
                return MediaObjectScanPage(
                    keys=tuple(stale_keys),
                    next_cursor=None,
                    has_more=False,
                    last_scanned_key=last_seen_canonical_key,
                )
            continuation_token = next_token

        return MediaObjectScanPage(
            keys=tuple(stale_keys),
            next_cursor=last_seen_canonical_key,
            has_more=last_seen_canonical_key is not None,
            last_scanned_key=last_seen_canonical_key,
        )
