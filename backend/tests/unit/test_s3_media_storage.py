import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from app.core.exceptions import ValidationDomainError
from app.modules.catalogue.storage import (
    LocalMediaStorageProvider,
    MediaStorageError,
    S3MediaStorageProvider,
    generate_product_image_storage_key,
)

pytestmark = pytest.mark.unit


class _InMemoryS3Transport(httpx.AsyncBaseTransport):
    """Fake S3-compatible HTTP endpoint supporting PUT, GET, HEAD, DELETE, ListObjectsV2."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str, datetime]] = {}
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.forced_error_status: int | None = None
        self.forced_transport_error: Exception | None = None
        self.max_list_keys: int = 2

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, str(request.url), dict(request.headers)))
        if self.forced_transport_error is not None:
            raise self.forced_transport_error
        if self.forced_error_status is not None:
            return httpx.Response(
                self.forced_error_status,
                text="<Error><Code>InternalError</Code></Error>",
                request=request,
            )

        assert "authorization" in {k.lower() for k in request.headers}
        assert "x-amz-date" in {k.lower() for k in request.headers}
        assert "x-amz-content-sha256" in {k.lower() for k in request.headers}

        parsed = urlsplit(str(request.url))
        # Path-style: /{bucket}/{object_key...}
        path_parts = parsed.path.lstrip("/").split("/", 1)
        bucket = path_parts[0] if path_parts else ""
        obj_key = path_parts[1] if len(path_parts) > 1 else ""

        if bucket != "grocery-prod-media":
            return httpx.Response(404, text="<Error><Code>NoSuchBucket</Code></Error>")

        if request.method == "PUT":
            ctype = request.headers.get("Content-Type", "application/octet-stream")
            self.objects[obj_key] = (
                request.content,
                ctype,
                datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
            )
            return httpx.Response(200, headers={"ETag": '"etag-1"'})

        if request.method == "GET" and "list-type=2" in parsed.query:
            qs = parse_qs(parsed.query)
            prefix = qs.get("prefix", [""])[0]
            start_after = qs.get("start-after", [None])[0]
            token = qs.get("continuation-token", [None])[0]
            matching = sorted(
                k
                for k in self.objects
                if k.startswith(prefix) and (start_after is None or k > start_after)
            )
            start_idx = int(token) if token is not None else 0
            page = matching[start_idx : start_idx + self.max_list_keys]
            next_idx = start_idx + len(page)
            truncated = next_idx < len(matching)
            contents_xml = "".join(
                f"<Contents><Key>{k}</Key>"
                f"<LastModified>{self.objects[k][2].strftime('%Y-%m-%dT%H:%M:%S.000Z')}</LastModified>"
                f"<Size>{len(self.objects[k][0])}</Size></Contents>"
                for k in page
            )
            trunc_xml = (
                f"<IsTruncated>true</IsTruncated><NextContinuationToken>{next_idx}</NextContinuationToken>"
                if truncated
                else "<IsTruncated>false</IsTruncated>"
            )
            xml_body = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<Name>{bucket}</Name><Prefix>{prefix}</Prefix>{trunc_xml}{contents_xml}"
                "</ListBucketResult>"
            )
            return httpx.Response(200, content=xml_body.encode("utf-8"))

        if request.method == "GET":
            item = self.objects.get(obj_key)
            if item is None:
                return httpx.Response(404, text="<Error><Code>NoSuchKey</Code></Error>")
            return httpx.Response(200, content=item[0], headers={"Content-Type": item[1]})

        if request.method == "HEAD":
            item = self.objects.get(obj_key)
            if item is None:
                return httpx.Response(404)
            return httpx.Response(
                200, headers={"Content-Type": item[1], "Content-Length": str(len(item[0]))}
            )

        if request.method == "DELETE":
            self.objects.pop(obj_key, None)
            return httpx.Response(204)

        return httpx.Response(405)


def _build_s3_provider(
    transport: _InMemoryS3Transport,
    *,
    key_prefix: str = "prod/store-1",
    public_base_url: str | None = None,
) -> S3MediaStorageProvider:
    return S3MediaStorageProvider(
        bucket="grocery-prod-media",
        region="eu-west-1",
        access_key_id="AKIA_FAKE_ACCESS_KEY",
        secret_access_key="super-secret-s3-credential-value-never-log",
        endpoint_url="https://s3.eu-west-1.internal:9000",
        key_prefix=key_prefix,
        public_base_url=public_base_url,
        force_path_style=True,
        http_client=httpx.AsyncClient(transport=transport),
    )


@pytest.mark.asyncio
async def test_s3_storage_put_get_exists_delete_and_prefix_isolation() -> None:
    transport = _InMemoryS3Transport()
    provider = _build_s3_provider(transport, key_prefix="prod/store-1")
    assert provider.provider_name == "s3"
    assert provider.is_persistent is True
    assert provider.supports_lifecycle_cleanup is True

    key = generate_product_image_storage_key(uuid4(), "png")
    payload = b"\x89PNG\r\n\x1a\nfake-png-bytes"
    stored = await provider.put_bytes(storage_key=key, data=payload, content_type="image/png")

    assert stored.provider == "s3"
    assert stored.storage_key == key
    assert stored.size_bytes == len(payload)
    # Default public URL still proxies through FastAPI /api/media/{key} for private buckets
    assert stored.public_url == f"/api/media/{key}"
    # Physical S3 object key includes isolated key prefix
    assert f"prod/store-1/{key}" in transport.objects
    assert await provider.object_exists(key) is True

    loaded = await provider.get_bytes(key)
    assert loaded is not None
    assert loaded.storage_key == key
    assert loaded.content == payload
    assert loaded.content_type == "image/png"

    await provider.delete_object(key)
    assert await provider.object_exists(key) is False
    assert await provider.get_bytes(key) is None
    # Repeated delete is idempotent
    await provider.delete_object(key)


@pytest.mark.asyncio
async def test_s3_storage_list_objects_older_than_paginates_and_isolates_prefixes() -> None:
    transport = _InMemoryS3Transport()
    provider = _build_s3_provider(transport, key_prefix="prod/store-1")
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    old_key_1 = generate_product_image_storage_key(uuid4(), "jpg")
    old_key_2 = generate_product_image_storage_key(uuid4(), "png")
    old_key_3 = generate_product_image_storage_key(uuid4(), "webp")
    fresh_key = generate_product_image_storage_key(uuid4(), "jpg")
    other_env_key = generate_product_image_storage_key(uuid4(), "jpg")

    transport.objects[f"prod/store-1/{old_key_1}"] = (b"a", "image/jpeg", now - timedelta(hours=30))
    transport.objects[f"prod/store-1/{old_key_2}"] = (b"b", "image/png", now - timedelta(hours=40))
    transport.objects[f"prod/store-1/{old_key_3}"] = (b"c", "image/webp", now - timedelta(hours=26))
    transport.objects[f"prod/store-1/{fresh_key}"] = (b"d", "image/jpeg", now - timedelta(hours=2))
    # Sibling prefix object must remain isolated and untouched
    transport.objects[f"staging/store-1/{other_env_key}"] = (
        b"e",
        "image/jpeg",
        now - timedelta(hours=99),
    )

    listed = await provider.list_objects_older_than(cutoff=now - timedelta(hours=24), limit=10)
    assert set(listed) == {old_key_1, old_key_2, old_key_3}
    assert fresh_key not in listed
    assert other_env_key not in listed


@pytest.mark.asyncio
async def test_s3_scan_objects_older_than_resumes_mid_page_via_start_after_cursor() -> None:
    transport = _InMemoryS3Transport()
    transport.max_list_keys = 10  # Larger than limit to cover mid-XML-page cursor split!
    provider = _build_s3_provider(transport, key_prefix="prod/store-1")
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    keys = sorted(generate_product_image_storage_key(uuid4(), "png") for _ in range(5))
    for k in keys:
        transport.objects[f"prod/store-1/{k}"] = (b"x", "image/png", now - timedelta(hours=40))

    page1 = await provider.scan_objects_older_than(cutoff=now - timedelta(hours=24), limit=2)
    assert page1.keys == tuple(keys[:2])
    assert page1.has_more is True
    assert page1.next_cursor == keys[1]

    page2 = await provider.scan_objects_older_than(
        cutoff=now - timedelta(hours=24), limit=2, start_after=page1.next_cursor
    )
    assert page2.keys == tuple(keys[2:4])
    assert page2.has_more is True
    assert page2.next_cursor == keys[3]

    page3 = await provider.scan_objects_older_than(
        cutoff=now - timedelta(hours=24), limit=2, start_after=page2.next_cursor
    )
    assert page3.keys == (keys[4],)
    assert page3.has_more is False
    assert page3.next_cursor is None


@pytest.mark.asyncio
async def test_s3_storage_supports_custom_public_cdn_base_url() -> None:
    transport = _InMemoryS3Transport()
    provider = _build_s3_provider(
        transport,
        key_prefix="catalog",
        public_base_url="https://media.grocerystore.ie/assets/",
    )
    key = generate_product_image_storage_key(uuid4(), "webp")
    assert provider.build_public_url(key) == f"https://media.grocerystore.ie/assets/catalog/{key}"


@pytest.mark.asyncio
async def test_s3_storage_error_handling_and_secret_redaction(
    caplog: pytest.LogCaptureFixture,
) -> None:
    transport = _InMemoryS3Transport()
    provider = _build_s3_provider(transport)
    key = generate_product_image_storage_key(uuid4(), "jpg")

    secret = "super-secret-s3-credential-value-never-log"
    assert secret not in repr(provider)
    assert "AKIA_FAKE_ACCESS_KEY" not in repr(provider)

    transport.forced_error_status = 503
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(MediaStorageError):
            await provider.put_bytes(storage_key=key, data=b"abc", content_type="image/jpeg")
        with pytest.raises(MediaStorageError):
            await provider.object_exists(key)
        with pytest.raises(MediaStorageError):
            await provider.get_bytes(key)
        with pytest.raises(MediaStorageError):
            await provider.delete_object(key)
        with pytest.raises(MediaStorageError):
            await provider.list_objects_older_than(cutoff=datetime.now(UTC))

    transport.forced_error_status = None
    transport.forced_transport_error = httpx.ConnectTimeout("timed out")
    with pytest.raises(MediaStorageError):
        await provider.put_bytes(storage_key=key, data=b"abc", content_type="image/jpeg")

    for record in caplog.records:
        msg = record.getMessage()
        assert secret not in msg
        assert "AKIA_FAKE_ACCESS_KEY" not in msg


@pytest.mark.parametrize(
    ("kwargs", "error_cls"),
    [
        ({"bucket": ""}, ValueError),
        ({"bucket": "Invalid_Bucket!"}, ValueError),
        ({"region": ""}, ValueError),
        ({"access_key_id": "", "secret_access_key": "sec"}, ValueError),
        ({"access_key_id": "ak", "secret_access_key": ""}, ValueError),
        ({"endpoint_url": "ftp://s3.example.com"}, ValueError),
        ({"key_prefix": "../escape"}, ValidationDomainError),
        ({"public_base_url": "not-a-url"}, ValueError),
    ],
)
def test_s3_storage_rejects_invalid_configuration(
    kwargs: dict[str, object], error_cls: type[Exception]
) -> None:
    base: dict[str, object] = {
        "bucket": "grocery-prod-media",
        "region": "eu-west-1",
        "access_key_id": "AKIA_TEST",
        "secret_access_key": "secret-test",
    }
    base.update(kwargs)
    with pytest.raises(error_cls):
        S3MediaStorageProvider(**base)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_local_storage_exposes_object_exists_and_ephemeral_capability(
    tmp_path: Path,
) -> None:
    local = LocalMediaStorageProvider(tmp_path)
    assert local.is_persistent is False
    assert local.supports_lifecycle_cleanup is True

    key = generate_product_image_storage_key(uuid4(), "png")
    assert await local.object_exists(key) is False
    await local.put_bytes(storage_key=key, data=b"\x89PNG\r\n\x1a\nok", content_type="image/png")
    assert await local.object_exists(key) is True
