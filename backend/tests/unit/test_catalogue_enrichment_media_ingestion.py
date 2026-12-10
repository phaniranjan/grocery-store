from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import httpcore
import httpx
import pytest
from app.core.exceptions import ConflictError, ValidationDomainError
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.enrichment.media_ingestion import (
    SafeExternalImageDownloader,
)
from app.modules.catalogue.enrichment.models_domain import (
    DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
    DEFAULT_ALLOWED_IMAGE_LICENSES,
    OFF_DATABASE_ATTRIBUTION,
    OFF_DATABASE_LICENSE,
    OFF_PROVIDER_NAME,
    EnrichableFieldName,
    EnrichmentFieldValidationStatus,
    EnrichmentStatus,
    ExternalCatalogueProduct,
    MarketRelevance,
    NormalizedFieldResult,
)
from app.modules.catalogue.enrichment.orm_models import (
    CatalogueEnrichmentFieldModel,
    CatalogueEnrichmentModel,
)
from app.modules.catalogue.enrichment.provider import (
    ProviderLookupOutcome,
    ProviderLookupResult,
)
from app.modules.catalogue.enrichment.schemas import (
    EnrichmentFieldReviewDecision,
    ReviewEnrichmentRequest,
    TriggerEnrichmentRequest,
)
from app.modules.catalogue.enrichment.service import CatalogueEnrichmentService
from app.modules.catalogue.models import CatalogueMediaAssetModel, ProductModel
from app.modules.catalogue.storage import (
    LocalMediaStorageProvider,
    generate_product_image_storage_key,
)
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.unit

# Minimal valid 1x1 PNG bytes
_VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    b"\x00\x00\x00\rIDATx\xdac`\x00\x00\x00\x02\x00\x01H\xaf\xa4q"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _MemoryState:
    def __init__(self) -> None:
        self.products: dict[UUID, ProductModel] = {}
        self.enrichments: dict[UUID, CatalogueEnrichmentModel] = {}
        self.fields: dict[UUID, list[CatalogueEnrichmentFieldModel]] = {}
        self.media_assets: dict[UUID, CatalogueMediaAssetModel] = {}
        self.audit_logs: list[AuditLogModel] = []
        self.open_uow_count = 0


class _TrackedUoW:
    def __init__(self, state: _MemoryState, *, fail_on_commit: bool = False) -> None:
        self._state = state
        self._fail_on_commit = fail_on_commit
        self.session: AsyncSession = cast(AsyncSession, None)
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self) -> "_TrackedUoW":
        self._state.open_uow_count += 1
        return self

    async def __aexit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self._state.open_uow_count -= 1

    async def commit(self) -> None:
        if self._fail_on_commit:
            raise RuntimeError("Simulated DB commit failure")
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _MemoryRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_product_by_id(
        self, product_id: UUID, *, for_update: bool = False
    ) -> ProductModel | None:
        _ = for_update
        return self._state.products.get(product_id)

    async def find_products_by_barcodes(self, candidates: Sequence[str]) -> list[ProductModel]:
        wanted = set(candidates)
        return [p for p in self._state.products.values() if p.barcode in wanted]

    async def get_enrichment_by_idempotency_key(
        self, idempotency_key: str
    ) -> CatalogueEnrichmentModel | None:
        return next(
            (e for e in self._state.enrichments.values() if e.idempotency_key == idempotency_key),
            None,
        )

    async def get_enrichment_by_id(
        self, enrichment_id: UUID, *, for_update: bool = False
    ) -> CatalogueEnrichmentModel | None:
        _ = for_update
        return self._state.enrichments.get(enrichment_id)

    async def list_fields_for_enrichment(
        self, enrichment_id: UUID, *, for_update: bool = False
    ) -> list[CatalogueEnrichmentFieldModel]:
        _ = for_update
        return sorted(self._state.fields.get(enrichment_id, []), key=lambda f: f.field_name)

    async def supersede_open_enrichments(
        self,
        *,
        provider: str,
        product_id: UUID | None,
        barcode: str,
        reviewed_at: datetime,
    ) -> list[CatalogueEnrichmentModel]:
        _ = (provider, product_id, barcode, reviewed_at)
        return []

    async def add_enrichment(self, enrichment: CatalogueEnrichmentModel) -> None:
        self._state.enrichments[enrichment.id] = enrichment

    async def add_enrichment_fields(self, fields: Sequence[CatalogueEnrichmentFieldModel]) -> None:
        for row in fields:
            self._state.fields.setdefault(row.enrichment_id, []).append(row)

    async def replace_enrichment_fields(
        self, enrichment_id: UUID, fields: Sequence[CatalogueEnrichmentFieldModel]
    ) -> None:
        self._state.fields[enrichment_id] = list(fields)

    async def list_enrichments(
        self,
        *,
        status: str | None = None,
        provider: str | None = None,
        market_relevance: str | None = None,
        product_id: UUID | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[CatalogueEnrichmentModel, ProductModel | None]], int]:
        _ = (status, provider, market_relevance, product_id, search, page, page_size)
        return [], 0

    async def get_media_asset_by_id(self, media_id: UUID) -> CatalogueMediaAssetModel | None:
        return self._state.media_assets.get(media_id)

    async def add_media_asset(self, asset: CatalogueMediaAssetModel) -> None:
        self._state.media_assets[asset.id] = asset

    async def delete_media_asset(self, asset: CatalogueMediaAssetModel) -> None:
        self._state.media_assets.pop(asset.id, None)

    async def purge_expired_raw_snapshots(self, *, cutoff: datetime, batch_size: int) -> int:
        _ = (cutoff, batch_size)
        return 0

    async def filter_existing_media_storage_keys(self, keys: Sequence[str]) -> set[str]:
        return set()


class _MemoryAuditRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _StubProvider:
    provider_name = OFF_PROVIDER_NAME

    def __init__(self, barcode: str, image_url: str) -> None:
        self._barcode = barcode
        self._image_url = image_url

    async def fetch_by_barcode(
        self, barcode: str, *, actor_key: str | None = None
    ) -> ProviderLookupResult:
        _ = actor_key
        ext = ExternalCatalogueProduct(
            provider=OFF_PROVIDER_NAME,
            provider_product_id=barcode,
            barcode=barcode,
            database_license=OFF_DATABASE_LICENSE,
            database_attribution=OFF_DATABASE_ATTRIBUTION,
            market_relevance=MarketRelevance.IRISH_MARKET,
            sales_markets_tags=["en:ireland"],
            source_countries_raw="Ireland",
            product_origin_tags=["en:ireland"],
            manufacturing_places_raw="Cork",
            field_results={
                EnrichableFieldName.BRAND: NormalizedFieldResult(
                    "Kerrygold", EnrichmentFieldValidationStatus.VALID
                ),
                EnrichableFieldName.IMAGE: NormalizedFieldResult(
                    {"source_url": self._image_url, "source_license": "cc-by-sa-3.0"},
                    EnrichmentFieldValidationStatus.VALID,
                    metadata={
                        "source_provider": OFF_PROVIDER_NAME,
                        "source_url": self._image_url,
                        "source_license": "cc-by-sa-3.0",
                        "source_attribution": "Open Food Facts contributor @irish_editor",
                    },
                ),
            },
        )
        return ProviderLookupResult(outcome=ProviderLookupOutcome.FOUND, product=ext)


async def _public_resolver(_host: str, _port: int) -> list[str]:
    return ["93.184.216.34"]


class TestSafeExternalImageDownloaderSSRF:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("url", "resolved_ips"),
        [
            ("http://images.openfoodfacts.org/img.png", ["93.184.216.34"]),
            ("https://user:pass@images.openfoodfacts.org/img.png", ["93.184.216.34"]),
            ("https://evil.example.com/img.png", ["93.184.216.34"]),
            ("https://images.openfoodfacts.org/img.png", ["127.0.0.1"]),
            ("https://images.openfoodfacts.org/img.png", ["169.254.169.254"]),
            ("https://images.openfoodfacts.org/img.png", ["10.0.0.5"]),
            ("https://images.openfoodfacts.org/img.png", ["::1"]),
        ],
    )
    async def test_blocks_unsafe_scheme_host_userinfo_and_private_ips(
        self, url: str, resolved_ips: list[str]
    ) -> None:
        async def resolver(_host: str, _port: int) -> list[str]:
            return resolved_ips

        downloader = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=1024 * 1024,
            resolver_fn=resolver,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(200, content=_VALID_PNG_BYTES)
                )
            ),
        )
        with pytest.raises(ValidationDomainError):
            await downloader.download_and_validate(
                source_url=url,
                source_license="cc-by-sa-3.0",
                source_attribution="Contributor",
            )

    @pytest.mark.asyncio
    async def test_rejects_redirects_spoofed_bytes_and_oversized_images(self) -> None:
        redirect_dl = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=1024 * 1024,
            resolver_fn=_public_resolver,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(302, headers={"Location": "https://127.0.0.1/secret"})
                )
            ),
        )
        with pytest.raises(ValidationDomainError, match="redirect"):
            await redirect_dl.download_and_validate(
                source_url="https://images.openfoodfacts.org/img.png",
                source_license="cc-by-sa-3.0",
                source_attribution="Contributor",
            )

        spoofed_dl = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=1024 * 1024,
            resolver_fn=_public_resolver,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(
                        200,
                        headers={"Content-Type": "image/png"},
                        content=b"not-actually-a-png",
                    )
                )
            ),
        )
        with pytest.raises(ValidationDomainError):
            await spoofed_dl.download_and_validate(
                source_url="https://images.openfoodfacts.org/img.png",
                source_license="cc-by-sa-3.0",
                source_attribution="Contributor",
            )

        oversized_dl = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=10,
            resolver_fn=_public_resolver,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(
                        200,
                        headers={"Content-Type": "image/png"},
                        content=_VALID_PNG_BYTES,
                    )
                )
            ),
        )
        with pytest.raises(ValidationDomainError, match="size"):
            await oversized_dl.download_and_validate(
                source_url="https://images.openfoodfacts.org/img.png",
                source_license="cc-by-sa-3.0",
                source_attribution="Contributor",
            )

    @pytest.mark.asyncio
    async def test_pins_validated_public_ip_despite_dns_rebinding_and_preserves_tls_sni(
        self,
    ) -> None:
        resolver_calls = 0

        async def rebinding_resolver(_host: str, _port: int) -> list[str]:
            nonlocal resolver_calls
            resolver_calls += 1
            if resolver_calls == 1:
                return ["93.184.216.34"]
            # Simulated DNS rebinding attack to loopback if second lookup ever occurred
            return ["127.0.0.1"]

        http_response_bytes = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: image/png\r\n"
            + f"Content-Length: {len(_VALID_PNG_BYTES)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + _VALID_PNG_BYTES
        )

        class _SpyAsyncStream(httpcore.AsyncNetworkStream):
            def __init__(self, payload: bytes) -> None:
                self._payload = payload
                self._offset = 0
                self.sni_hostnames: list[str | None] = []

            async def read(
                self,
                max_bytes: int,
                timeout: float | None = None,  # noqa: ASYNC109
            ) -> bytes:
                _ = timeout
                if self._offset >= len(self._payload):
                    return b""
                chunk = self._payload[self._offset : self._offset + max_bytes]
                self._offset += len(chunk)
                return chunk

            async def write(
                self,
                buffer: bytes,
                timeout: float | None = None,  # noqa: ASYNC109
            ) -> None:
                _ = (buffer, timeout)

            async def aclose(self) -> None:
                return None

            async def start_tls(
                self,
                ssl_context: object,
                server_hostname: str | None = None,
                timeout: float | None = None,  # noqa: ASYNC109
            ) -> httpcore.AsyncNetworkStream:
                _ = (ssl_context, timeout)
                self.sni_hostnames.append(server_hostname)
                return self

            def get_extra_info(self, info: str) -> object:
                if info == "ssl_object":
                    return None
                return ("93.184.216.34", 443) if info == "server_addr" else None

        spy_stream = _SpyAsyncStream(http_response_bytes)

        class _SpyNetworkBackend(httpcore.AsyncNetworkBackend):
            def __init__(self) -> None:
                self.connected_targets: list[tuple[str, int]] = []

            async def connect_tcp(
                self,
                host: str,
                port: int,
                timeout: float | None = None,  # noqa: ASYNC109
                local_address: str | None = None,
                socket_options: object = None,
            ) -> httpcore.AsyncNetworkStream:
                _ = (timeout, local_address, socket_options)
                self.connected_targets.append((host, port))
                return spy_stream

            async def connect_unix_socket(
                self,
                path: str,
                timeout: float | None = None,  # noqa: ASYNC109
                socket_options: object = None,
            ) -> httpcore.AsyncNetworkStream:
                raise AssertionError("Unix socket must never be dialed")

            async def sleep(self, seconds: float) -> None:
                _ = seconds

        spy_backend = _SpyNetworkBackend()
        downloader = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=1024 * 1024,
            resolver_fn=rebinding_resolver,
            network_backend=spy_backend,
        )
        result = await downloader.download_and_validate(
            source_url="https://images.openfoodfacts.org/images/products/539/151/659/0013/front.png",
            source_license="cc-by-sa-3.0",
            source_attribution="Open Food Facts contributor @irish_editor",
        )
        assert result.content == _VALID_PNG_BYTES
        assert resolver_calls == 1
        assert spy_backend.connected_targets == [("93.184.216.34", 443)]
        assert spy_stream.sni_hostnames == ["images.openfoodfacts.org"]

    @pytest.mark.asyncio
    async def test_pinned_network_backend_refuses_unpinned_hosts_private_ips_and_unix_sockets(
        self,
    ) -> None:
        from app.modules.catalogue.enrichment.media_ingestion import (
            _PinnedPublicIpNetworkBackend,
        )

        backend = _PinnedPublicIpNetworkBackend(
            pinned_targets={
                ("images.openfoodfacts.org", 443): "93.184.216.34",
                ("rebound.example.com", 443): "127.0.0.1",
            }
        )
        with pytest.raises(OSError, match="unpinned or non-public"):
            await backend.connect_tcp("other.example.com", 443)
        with pytest.raises(OSError, match="unpinned or non-public"):
            await backend.connect_tcp("rebound.example.com", 443)
        with pytest.raises(OSError, match="Unix domain sockets"):
            await backend.connect_unix_socket("/tmp/docker.sock")


class TestDecoupledImageIngestionAndCompensation:
    @pytest.mark.asyncio
    async def test_downloads_outside_tx_stores_provenance_and_retires_old_image(
        self, tmp_path: Path
    ) -> None:
        now = datetime.now(UTC)
        state = _MemoryState()
        product_id = uuid4()
        old_key = generate_product_image_storage_key(product_id, "png")
        storage = LocalMediaStorageProvider(tmp_path)
        await storage.put_bytes(storage_key=old_key, data=b"old-img", content_type="image/png")

        old_media_id = uuid4()
        state.media_assets[old_media_id] = CatalogueMediaAssetModel(
            id=old_media_id,
            product_id=product_id,
            storage_provider="local",
            storage_key=old_key,
            original_filename="old.png",
            content_type="image/png",
            size_bytes=7,
            sha256_checksum="a" * 64,
            public_url=storage.build_public_url(old_key),
            created_at=now,
        )
        product = ProductModel(
            id=product_id,
            category_id=uuid4(),
            tax_category_id=uuid4(),
            sku="BUTTER-1",
            barcode="5391516590013",
            name="Butter 250g",
            slug="butter-250g",
            brand=None,
            description=None,
            pricing_unit="UNIT",
            unit_display_label="250g",
            estimated_weight_grams=None,
            unit_price_incl_vat=Decimal("3.20"),
            compare_at_price=None,
            deposit_amount_eur=Decimal("0.00"),
            allergens=[],
            dietary_tags=[],
            image_url=storage.build_public_url(old_key),
            image_media_id=old_media_id,
            is_age_restricted=False,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        state.products[product_id] = product

        observed_open_uow_during_http: list[int] = []

        async def img_handler(_request: httpx.Request) -> httpx.Response:
            observed_open_uow_during_http.append(state.open_uow_count)
            return httpx.Response(
                200,
                headers={"Content-Type": "image/png"},
                content=_VALID_PNG_BYTES,
            )

        downloader = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=1024 * 1024,
            resolver_fn=_public_resolver,
            client=httpx.AsyncClient(transport=httpx.MockTransport(img_handler)),
        )
        image_url = "https://images.openfoodfacts.org/images/products/539/151/659/0013/front.png"
        service = CatalogueEnrichmentService(
            uow_factory=lambda: cast(UnitOfWork, _TrackedUoW(state)),
            provider=_StubProvider("5391516590013", image_url),
            repo_factory=lambda _s: _MemoryRepo(state),
            audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
            media_storage=storage,
            image_downloader=downloader,
            allow_external_images=True,
            clock=lambda: now,
        )

        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product_id),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

        reviewed = await service.review_enrichment(
            staged.id,
            ReviewEnrichmentRequest(
                decisions=[
                    EnrichmentFieldReviewDecision(
                        field_name=EnrichableFieldName.IMAGE, decision="APPROVE"
                    ),
                    EnrichmentFieldReviewDecision(
                        field_name=EnrichableFieldName.BRAND, decision="APPROVE"
                    ),
                ]
            ),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

        assert reviewed.status == EnrichmentStatus.APPROVED
        # Zero DB UoW transaction was open during HTTP download
        assert observed_open_uow_during_http == [0]
        assert product.brand == "Kerrygold"
        assert product.image_media_id is not None
        assert product.image_media_id != old_media_id
        new_asset = state.media_assets[product.image_media_id]
        assert new_asset.source_provider == OFF_PROVIDER_NAME
        assert new_asset.source_license == "cc-by-sa-3.0"
        assert new_asset.source_attribution == "Open Food Facts contributor @irish_editor"
        assert new_asset.source_url == image_url
        stored = await storage.get_bytes(new_asset.storage_key)
        assert stored is not None and stored.content == _VALID_PNG_BYTES
        # Replaced image deleted post-commit
        assert await storage.get_bytes(old_key) is None

    @pytest.mark.asyncio
    async def test_compensates_stored_image_when_tx2_fails_or_becomes_stale(
        self, tmp_path: Path
    ) -> None:
        now = datetime.now(UTC)
        state = _MemoryState()
        product_id = uuid4()
        product = ProductModel(
            id=product_id,
            category_id=uuid4(),
            tax_category_id=uuid4(),
            sku="BUTTER-2",
            barcode="5391516590013",
            name="Butter 250g",
            slug="butter-250g-2",
            brand=None,
            description=None,
            pricing_unit="UNIT",
            unit_display_label="250g",
            estimated_weight_grams=None,
            unit_price_incl_vat=Decimal("3.20"),
            compare_at_price=None,
            deposit_amount_eur=Decimal("0.00"),
            allergens=[],
            dietary_tags=[],
            image_url=None,
            image_media_id=None,
            is_age_restricted=False,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        state.products[product_id] = product
        storage = LocalMediaStorageProvider(tmp_path)

        # Simulate another admin editing product.brand DURING Phase 2 HTTP download!
        async def racing_img_handler(_request: httpx.Request) -> httpx.Response:
            product.brand = "Concurrent Brand Update"
            return httpx.Response(
                200,
                headers={"Content-Type": "image/png"},
                content=_VALID_PNG_BYTES,
            )

        downloader = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=1024 * 1024,
            resolver_fn=_public_resolver,
            client=httpx.AsyncClient(transport=httpx.MockTransport(racing_img_handler)),
        )
        image_url = "https://images.openfoodfacts.org/images/products/539/151/659/0013/front.png"
        service = CatalogueEnrichmentService(
            uow_factory=lambda: cast(UnitOfWork, _TrackedUoW(state)),
            provider=_StubProvider("5391516590013", image_url),
            repo_factory=lambda _s: _MemoryRepo(state),
            audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
            media_storage=storage,
            image_downloader=downloader,
            allow_external_images=True,
            clock=lambda: now,
        )

        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product_id),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

        with pytest.raises(ConflictError, match="changed after enrichment staging"):
            await service.review_enrichment(
                staged.id,
                ReviewEnrichmentRequest(
                    decisions=[
                        EnrichmentFieldReviewDecision(
                            field_name=EnrichableFieldName.IMAGE, decision="APPROVE"
                        ),
                        EnrichmentFieldReviewDecision(
                            field_name=EnrichableFieldName.BRAND, decision="APPROVE"
                        ),
                    ]
                ),
                actor_user_id=uuid4(),
                actor_role=UserRole.ADMIN,
                ip_address=None,
                request_id=None,
            )

        # Product untouched and compensating delete removed any stored media bytes
        assert product.image_media_id is None
        assert product.image_url is None
        stored_files = (
            list((tmp_path / "products").rglob("*.*")) if (tmp_path / "products").exists() else []
        )
        assert stored_files == []
        assert len(state.media_assets) == 0

    @pytest.mark.asyncio
    async def test_compensates_stored_image_when_tx2_commit_raises(self, tmp_path: Path) -> None:
        now = datetime.now(UTC)
        state = _MemoryState()
        product_id = uuid4()
        product = ProductModel(
            id=product_id,
            category_id=uuid4(),
            tax_category_id=uuid4(),
            sku="BUTTER-3",
            barcode="5391516590013",
            name="Butter 250g",
            slug="butter-250g-3",
            brand=None,
            description=None,
            pricing_unit="UNIT",
            unit_display_label="250g",
            estimated_weight_grams=None,
            unit_price_incl_vat=Decimal("3.20"),
            compare_at_price=None,
            deposit_amount_eur=Decimal("0.00"),
            allergens=[],
            dietary_tags=[],
            image_url=None,
            image_media_id=None,
            is_age_restricted=False,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        state.products[product_id] = product
        storage = LocalMediaStorageProvider(tmp_path)
        downloader = SafeExternalImageDownloader(
            allowed_hosts=DEFAULT_ALLOWED_EXTERNAL_IMAGE_HOSTS,
            allowed_licenses=DEFAULT_ALLOWED_IMAGE_LICENSES,
            max_bytes=1024 * 1024,
            resolver_fn=_public_resolver,
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(
                        200,
                        headers={"Content-Type": "image/png"},
                        content=_VALID_PNG_BYTES,
                    )
                )
            ),
        )
        uow_calls = 0

        def fail_on_tx2_uow() -> UnitOfWork:
            nonlocal uow_calls
            uow_calls += 1
            # Trigger calls: 1 read UoW + 1 write UoW; Review calls: Tx1 (3), Tx2 (4)
            return cast(UnitOfWork, _TrackedUoW(state, fail_on_commit=(uow_calls == 4)))

        service = CatalogueEnrichmentService(
            uow_factory=fail_on_tx2_uow,
            provider=_StubProvider(
                "5391516590013",
                "https://images.openfoodfacts.org/images/products/539/151/659/0013/front.png",
            ),
            repo_factory=lambda _s: _MemoryRepo(state),
            audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
            media_storage=storage,
            image_downloader=downloader,
            allow_external_images=True,
            clock=lambda: now,
        )
        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product_id),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

        with pytest.raises(RuntimeError, match="Simulated DB commit failure"):
            await service.review_enrichment(
                staged.id,
                ReviewEnrichmentRequest(
                    decisions=[
                        EnrichmentFieldReviewDecision(
                            field_name=EnrichableFieldName.IMAGE, decision="APPROVE"
                        )
                    ]
                ),
                actor_user_id=uuid4(),
                actor_role=UserRole.ADMIN,
                ip_address=None,
                request_id=None,
            )

        stored_files = (
            list((tmp_path / "products").rglob("*.*")) if (tmp_path / "products").exists() else []
        )
        assert stored_files == []
