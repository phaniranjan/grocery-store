import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from app.core.exceptions import ValidationDomainError

_ALLOWED_STORAGE_KEY_RE = re.compile(
    r"^products/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/[0-9a-f]{32}\.(jpg|png|webp)$"
)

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


class MediaStorageProvider(Protocol):
    """Provider-independent interface for storing, retrieving, and deleting media objects.

    Implementations may store objects locally on disk (dev/CI) or issue/proxy calls
    to an S3-compatible object store in production.
    """

    @property
    def provider_name(self) -> str: ...

    def build_public_url(self, storage_key: str) -> str: ...

    async def put_bytes(
        self,
        *,
        storage_key: str,
        data: bytes,
        content_type: str,
    ) -> StoredMediaObject: ...

    async def get_bytes(self, storage_key: str) -> RetrievedMediaObject | None: ...

    async def delete_object(self, storage_key: str) -> None: ...

    async def list_objects_older_than(self, *, cutoff: datetime, limit: int = 500) -> list[str]: ...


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

    async def delete_object(self, storage_key: str) -> None:
        target = self._resolve_target_path(storage_key)
        target.unlink(missing_ok=True)

    async def list_objects_older_than(self, *, cutoff: datetime, limit: int = 500) -> list[str]:
        if limit < 1:
            return []
        products_root = self._root_dir / "products"
        if not products_root.is_dir():
            return []
        cutoff_ts = cutoff.astimezone(UTC).timestamp()
        stale_keys: list[str] = []
        for path in products_root.rglob("*"):
            if not path.is_file() or path.name.startswith("."):
                continue
            try:
                rel_key = path.relative_to(self._root_dir).as_posix()
                validate_storage_key(rel_key)
                stat_result = path.stat()
            except (ValidationDomainError, OSError):
                continue
            if stat_result.st_mtime < cutoff_ts:
                stale_keys.append(rel_key)
                if len(stale_keys) >= limit:
                    break
        return stale_keys
