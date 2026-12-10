import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.enrichment.models_domain import (
    OFF_DATABASE_ATTRIBUTION,
    OFF_DATABASE_LICENSE,
    OFF_PROVIDER_NAME,
    EnrichableFieldName,
    EnrichmentFieldReviewStatus,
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
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.unit


class _MemoryState:
    def __init__(self) -> None:
        self.products: dict[UUID, ProductModel] = {}
        self.enrichments: dict[UUID, CatalogueEnrichmentModel] = {}
        self.fields: dict[UUID, list[CatalogueEnrichmentFieldModel]] = {}
        self.media_assets: dict[UUID, CatalogueMediaAssetModel] = {}
        self.audit_logs: list[AuditLogModel] = []


class _MemoryUoW:
    def __init__(self, state: _MemoryState) -> None:
        self.state = state
        self.session: AsyncSession = cast(AsyncSession, None)
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self) -> "_MemoryUoW":
        return self

    async def __aexit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        return None

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _MemoryEnrichmentRepo:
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
        changed: list[CatalogueEnrichmentModel] = []
        for row in self._state.enrichments.values():
            if row.provider != provider or row.status not in {"PENDING", "PARTIALLY_APPROVED"}:
                continue
            if (product_id is not None and row.product_id == product_id) or (
                product_id is None and row.product_id is None and row.barcode == barcode
            ):
                row.status = EnrichmentStatus.SUPERSEDED.value
                row.reviewed_at = reviewed_at
                changed.append(row)
        return changed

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
        rows = list(self._state.enrichments.values())
        if status:
            rows = [r for r in rows if r.status == status]
        if provider:
            rows = [r for r in rows if r.provider == provider]
        if market_relevance:
            rows = [r for r in rows if r.market_relevance == market_relevance]
        if product_id is not None:
            rows = [r for r in rows if r.product_id == product_id]
        if search:
            term = search.strip().lower()
            rows = [
                r
                for r in rows
                if term in r.barcode.lower()
                or (
                    r.product_id is not None
                    and term in (self._state.products[r.product_id].name.lower())
                )
            ]
        total = len(rows)
        offset = (page - 1) * page_size
        sliced = rows[offset : offset + page_size]
        return [
            (r, self._state.products.get(r.product_id) if r.product_id else None) for r in sliced
        ], total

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
        existing = {m.storage_key for m in self._state.media_assets.values()}
        return {k for k in keys if k in existing}


class _MemoryAuditRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _StubProvider:
    provider_name = OFF_PROVIDER_NAME

    def __init__(self, result: ProviderLookupResult | Exception) -> None:
        self.result = result
        self.calls: list[str] = []

    async def fetch_by_barcode(
        self, barcode: str, *, actor_key: str | None = None
    ) -> ProviderLookupResult:
        _ = actor_key
        self.calls.append(barcode)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _make_product(
    *,
    barcode: str | None = "5391516590013",
    name: str = "Store Milk 1L",
    brand: str | None = "Internal Dairy",
) -> ProductModel:
    now = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
    return ProductModel(
        id=uuid4(),
        category_id=uuid4(),
        tax_category_id=uuid4(),
        sku=f"SKU-{uuid4().hex[:6]}",
        barcode=barcode,
        name=name,
        slug=f"slug-{uuid4().hex[:6]}",
        brand=brand,
        description="Original store description",
        pricing_unit="UNIT",
        unit_display_label="1L",
        estimated_weight_grams=None,
        unit_price_incl_vat=Decimal("1.95"),
        compare_at_price=None,
        deposit_amount_eur=Decimal("0.00"),
        allergens=["Milk"],
        dietary_tags=[],
        image_url=None,
        image_media_id=None,
        is_age_restricted=False,
        is_active=True,
        created_at=now,
        updated_at=now,
        ingredients_text=None,
        nutrition_info=None,
    )


def _make_external_result(
    *,
    barcode: str = "5391516590013",
    name: str | None = "Avonmore Whole Milk 1L",
    brand: str | None = "Avonmore",
    ingredients_text: str | None = "Whole Pasteurised Cow's Milk.",
    bad_name: bool = False,
) -> ProviderLookupResult:
    field_results: dict[EnrichableFieldName, NormalizedFieldResult] = {
        EnrichableFieldName.NAME: (
            NormalizedFieldResult(
                None,
                EnrichmentFieldValidationStatus.INVALID,
                ("Product name exceeds maximum length of 200 characters.",),
            )
            if bad_name
            else NormalizedFieldResult(name, EnrichmentFieldValidationStatus.VALID)
        ),
        EnrichableFieldName.BRAND: (
            NormalizedFieldResult(brand, EnrichmentFieldValidationStatus.VALID)
            if brand
            else NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
        ),
        EnrichableFieldName.DESCRIPTION: NormalizedFieldResult(
            None, EnrichmentFieldValidationStatus.MISSING
        ),
        EnrichableFieldName.INGREDIENTS_TEXT: (
            NormalizedFieldResult(ingredients_text, EnrichmentFieldValidationStatus.VALID)
            if ingredients_text
            else NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
        ),
        EnrichableFieldName.ALLERGENS: NormalizedFieldResult(
            ["Milk"], EnrichmentFieldValidationStatus.VALID
        ),
        EnrichableFieldName.DIETARY_TAGS: NormalizedFieldResult(
            ["Vegetarian"], EnrichmentFieldValidationStatus.VALID
        ),
        EnrichableFieldName.NUTRITION_INFO: NormalizedFieldResult(
            {"source_basis": "100ml", "per_100": {"energy_kcal": "64"}},
            EnrichmentFieldValidationStatus.VALID,
        ),
        EnrichableFieldName.IMAGE: NormalizedFieldResult(
            None,
            EnrichmentFieldValidationStatus.UNAVAILABLE,
            ("External image ingestion is disabled by store configuration.",),
        ),
    }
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
        manufacturing_places_raw="Kilkenny, Ireland",
        field_results=field_results,
    )
    return ProviderLookupResult(
        outcome=ProviderLookupOutcome.FOUND,
        product=ext,
        sanitized_raw_snapshot={"code": barcode, "product_name": name or "X"},
    )


def _build_service(
    state: _MemoryState,
    provider: _StubProvider,
    now: datetime,
) -> CatalogueEnrichmentService:
    return CatalogueEnrichmentService(
        uow_factory=lambda: cast(UnitOfWork, _MemoryUoW(state)),
        provider=provider,
        repo_factory=lambda _s: _MemoryEnrichmentRepo(state),
        audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
        snapshot_retention_days=30,
        clock=lambda: now,
    )


class TestEnrichmentStagingAndMatching:
    @pytest.mark.asyncio
    async def test_stages_without_modifying_live_product_and_keeps_audit_compact(self) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product
        service = _build_service(state, _StubProvider(_make_external_result()), now)

        detail = await service.trigger_enrichment(
            TriggerEnrichmentRequest(barcode="5391516590013"),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address="127.0.0.1",
            request_id="req-1",
            idempotency_key="idem-1",
        )

        assert detail.status == EnrichmentStatus.PENDING
        assert detail.product_id == product.id
        assert detail.market_relevance == MarketRelevance.IRISH_MARKET
        assert product.name == "Store Milk 1L"
        assert product.brand == "Internal Dairy"
        assert product.ingredients_text is None
        assert len(state.audit_logs) == 1
        assert state.audit_logs[0].action == "CATALOGUE_ENRICHMENT_STAGED"
        assert "raw_snapshot" not in (state.audit_logs[0].after_state or {})

        # Repeating same idempotency key does not re-call upstream provider
        replayed = await service.trigger_enrichment(
            TriggerEnrichmentRequest(barcode="5391516590013"),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
            idempotency_key="idem-1",
        )
        assert replayed.id == detail.id
        assert len(service._provider.calls) == 1  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_rejects_unmatched_barcode_ambiguous_match_and_mismatch(self) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        service = _build_service(state, _StubProvider(_make_external_result()), now)

        with pytest.raises(NotFoundError):
            await service.trigger_enrichment(
                TriggerEnrichmentRequest(barcode="5391516590013"),
                actor_user_id=uuid4(),
                actor_role=UserRole.ADMIN,
                ip_address=None,
                request_id=None,
            )

        p1 = _make_product(barcode="5391516590013", name="Product A")
        p2 = _make_product(barcode="5391516590013", name="Product B")
        state.products[p1.id] = p1
        state.products[p2.id] = p2

        with pytest.raises(ConflictError, match="Multiple internal products"):
            await service.trigger_enrichment(
                TriggerEnrichmentRequest(barcode="5391516590013"),
                actor_user_id=uuid4(),
                actor_role=UserRole.ADMIN,
                ip_address=None,
                request_id=None,
            )

        with pytest.raises(ConflictError, match="does not match"):
            await service.trigger_enrichment(
                TriggerEnrichmentRequest(product_id=p1.id, barcode="5391516590020"),
                actor_user_id=uuid4(),
                actor_role=UserRole.ADMIN,
                ip_address=None,
                request_id=None,
            )

    @pytest.mark.asyncio
    async def test_records_failed_enrichment_and_recovers_on_retry(self) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product
        provider = _StubProvider(ExternalServiceUnavailableError("Upstream timeout"))
        service = _build_service(state, provider, now)

        failed = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product.id),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )
        assert failed.status == EnrichmentStatus.FAILED
        assert failed.last_error_code == "PROVIDER_UNAVAILABLE"

        provider.result = _make_external_result()
        retried = await service.retry_enrichment(
            failed.id,
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )
        assert retried.status == EnrichmentStatus.PENDING
        assert retried.retry_count == 1
        assert retried.last_error_code is None
        assert len(retried.fields) == len(EnrichableFieldName)


class TestFieldApprovalOptimisticConcurrencyAndTransitions:
    @pytest.mark.asyncio
    async def test_partial_approve_reject_transitions_and_idempotency(self) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product
        service = _build_service(state, _StubProvider(_make_external_result()), now)
        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product.id),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

        # Partial approval: approve ingredients + reject name
        reviewed = await service.review_enrichment(
            staged.id,
            ReviewEnrichmentRequest(
                decisions=[
                    EnrichmentFieldReviewDecision(
                        field_name=EnrichableFieldName.INGREDIENTS_TEXT,
                        decision="APPROVE",
                    ),
                    EnrichmentFieldReviewDecision(
                        field_name=EnrichableFieldName.NAME,
                        decision="REJECT",
                    ),
                ]
            ),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )
        assert reviewed.status == EnrichmentStatus.PARTIALLY_APPROVED
        assert product.ingredients_text == "Whole Pasteurised Cow's Milk."
        assert product.name == "Store Milk 1L"
        assert product.unit_price_incl_vat == Decimal("1.95")

        # Duplicate identical approval is idempotent without error
        replayed = await service.review_enrichment(
            staged.id,
            ReviewEnrichmentRequest(
                decisions=[
                    EnrichmentFieldReviewDecision(
                        field_name=EnrichableFieldName.INGREDIENTS_TEXT,
                        decision="APPROVE",
                    )
                ]
            ),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )
        assert replayed.status == EnrichmentStatus.PARTIALLY_APPROVED

        # Conflicting decision on already-decided field raises ConflictError
        with pytest.raises(ConflictError):
            await service.review_enrichment(
                staged.id,
                ReviewEnrichmentRequest(
                    decisions=[
                        EnrichmentFieldReviewDecision(
                            field_name=EnrichableFieldName.NAME,
                            decision="APPROVE",
                        )
                    ]
                ),
                actor_user_id=uuid4(),
                actor_role=UserRole.STORE_MANAGER,
                ip_address=None,
                request_id=None,
            )

    @pytest.mark.asyncio
    async def test_optimistic_concurrency_rejects_stale_product_field_and_leaves_db_clean(
        self,
    ) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product
        service = _build_service(state, _StubProvider(_make_external_result()), now)
        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product.id),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

        # Simulate concurrent admin edit to product.brand after staging
        product.brand = "Edited Elsewhere"

        with pytest.raises(ConflictError, match="changed after enrichment staging"):
            await service.review_enrichment(
                staged.id,
                ReviewEnrichmentRequest(
                    decisions=[
                        EnrichmentFieldReviewDecision(
                            field_name=EnrichableFieldName.BRAND,
                            decision="APPROVE",
                        ),
                        EnrichmentFieldReviewDecision(
                            field_name=EnrichableFieldName.INGREDIENTS_TEXT,
                            decision="APPROVE",
                        ),
                    ]
                ),
                actor_user_id=uuid4(),
                actor_role=UserRole.ADMIN,
                ip_address=None,
                request_id=None,
            )

        # Neither field was applied because the approval transaction rejected stale data
        assert product.brand == "Edited Elsewhere"
        assert product.ingredients_text is None

    @pytest.mark.asyncio
    async def test_blocks_approving_invalid_or_missing_or_unavailable_fields(self) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product
        service = _build_service(
            state,
            _StubProvider(_make_external_result(bad_name=True)),
            now,
        )
        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product.id),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

        for unapprovable in (
            EnrichableFieldName.NAME,  # INVALID
            EnrichableFieldName.DESCRIPTION,  # MISSING
            EnrichableFieldName.IMAGE,  # UNAVAILABLE
        ):
            with pytest.raises(ValidationDomainError):
                await service.review_enrichment(
                    staged.id,
                    ReviewEnrichmentRequest(
                        decisions=[
                            EnrichmentFieldReviewDecision(
                                field_name=unapprovable,
                                decision="APPROVE",
                            )
                        ]
                    ),
                    actor_user_id=uuid4(),
                    actor_role=UserRole.ADMIN,
                    ip_address=None,
                    request_id=None,
                )

    @pytest.mark.asyncio
    async def test_rejecting_all_valid_fields_moves_enrichment_to_rejected(self) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product
        service = _build_service(state, _StubProvider(_make_external_result()), now)
        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product.id),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )

        dismissed = await service.reject_pending_enrichment(
            staged.id,
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )
        assert dismissed.status == EnrichmentStatus.REJECTED
        assert all(
            f.review_status
            in {EnrichmentFieldReviewStatus.REJECTED, EnrichmentFieldReviewStatus.INVALID}
            for f in dismissed.fields
        )

    @pytest.mark.asyncio
    async def test_reject_pending_when_zero_valid_fields_writes_audit_entry(self) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product

        # Build external product where every single field is MISSING/UNAVAILABLE (0 PENDING fields)
        empty_ext = ExternalCatalogueProduct(
            provider=OFF_PROVIDER_NAME,
            provider_product_id="5391516590013",
            barcode="5391516590013",
            database_license=OFF_DATABASE_LICENSE,
            database_attribution=OFF_DATABASE_ATTRIBUTION,
            market_relevance=MarketRelevance.UNKNOWN,
            sales_markets_tags=[],
            source_countries_raw=None,
            product_origin_tags=[],
            manufacturing_places_raw=None,
            field_results={
                field_name: NormalizedFieldResult(None, EnrichmentFieldValidationStatus.MISSING)
                for field_name in EnrichableFieldName
            },
        )
        service = _build_service(
            state,
            _StubProvider(
                ProviderLookupResult(outcome=ProviderLookupOutcome.FOUND, product=empty_ext)
            ),
            now,
        )
        staged = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product.id),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address="127.0.0.1",
            request_id="req-empty",
        )
        assert staged.status == EnrichmentStatus.PENDING
        assert staged.pending_field_count == 0
        staged_audit_count = len(state.audit_logs)

        rejected = await service.reject_pending_enrichment(
            staged.id,
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address="127.0.0.1",
            request_id="req-reject-empty",
        )
        assert rejected.status == EnrichmentStatus.REJECTED
        assert len(state.audit_logs) == staged_audit_count + 1
        review_audit = state.audit_logs[-1]
        assert review_audit.action == "CATALOGUE_ENRICHMENT_REVIEWED"
        assert review_audit.before_state == {"status": "PENDING"}
        assert review_audit.after_state is not None
        assert review_audit.after_state["status"] == "REJECTED"

    @pytest.mark.asyncio
    async def test_concurrent_retry_claims_ownership_and_blocks_duplicate_provider_call(
        self,
    ) -> None:
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product

        class _BarrierProvider:
            provider_name = OFF_PROVIDER_NAME

            def __init__(self) -> None:
                self.calls = 0
                self.entered = asyncio.Event()
                self.release = asyncio.Event()

            async def fetch_by_barcode(
                self, barcode: str, *, actor_key: str | None = None
            ) -> ProviderLookupResult:
                _ = (barcode, actor_key)
                self.calls += 1
                if self.calls == 1:
                    return ProviderLookupResult(outcome=ProviderLookupOutcome.NOT_FOUND)
                self.entered.set()
                await self.release.wait()
                return _make_external_result()

        # First fail staging with a failing provider, then retry with a barrier provider
        failing_service = _build_service(
            state, _StubProvider(ExternalServiceUnavailableError("Transient outage")), now
        )
        failed = await failing_service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product.id),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )
        assert failed.status == EnrichmentStatus.FAILED

        barrier_provider = _BarrierProvider()
        barrier_provider.calls = 1  # skip call 1 branch
        retry_service = CatalogueEnrichmentService(
            uow_factory=lambda: cast(UnitOfWork, _MemoryUoW(state)),
            provider=barrier_provider,
            repo_factory=lambda _s: _MemoryEnrichmentRepo(state),
            audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
            clock=lambda: now,
        )

        first_task = asyncio.create_task(
            retry_service.retry_enrichment(
                failed.id,
                actor_user_id=uuid4(),
                actor_role=UserRole.STORE_MANAGER,
                ip_address=None,
                request_id="retry-1",
            )
        )
        await barrier_provider.entered.wait()
        assert state.enrichments[failed.id].status == EnrichmentStatus.RETRYING.value

        with pytest.raises(ConflictError, match="already in progress"):
            await retry_service.retry_enrichment(
                failed.id,
                actor_user_id=uuid4(),
                actor_role=UserRole.ADMIN,
                ip_address=None,
                request_id="retry-2",
            )

        barrier_provider.release.set()
        recovered = await first_task
        assert recovered.status == EnrichmentStatus.PENDING
        assert recovered.retry_count == 1
        assert (
            barrier_provider.calls == 2
        )  # only ONE provider HTTP call executed across both retries

    @pytest.mark.asyncio
    async def test_retry_reclaims_expired_lease_and_releases_on_not_found(self) -> None:
        clock_now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        state = _MemoryState()
        product = _make_product()
        state.products[product.id] = product

        provider = _StubProvider(ExternalServiceUnavailableError("Transient outage"))
        service = CatalogueEnrichmentService(
            uow_factory=lambda: cast(UnitOfWork, _MemoryUoW(state)),
            provider=provider,
            repo_factory=lambda _s: _MemoryEnrichmentRepo(state),
            audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
            retry_lease_ttl=timedelta(minutes=5),
            clock=lambda: clock_now,
        )
        failed = await service.trigger_enrichment(
            TriggerEnrichmentRequest(product_id=product.id),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )

        # Simulate crashed previous worker leaving RETRYING row past lease TTL
        state.enrichments[failed.id].status = EnrichmentStatus.RETRYING.value
        state.enrichments[failed.id].retry_claimed_at = clock_now - timedelta(minutes=6)

        # First reclaim hits NOT_FOUND: record must safely release RETRYING -> FAILED
        provider.result = ProviderLookupResult(outcome=ProviderLookupOutcome.NOT_FOUND)
        with pytest.raises(NotFoundError):
            await service.retry_enrichment(
                failed.id,
                actor_user_id=uuid4(),
                actor_role=UserRole.STORE_MANAGER,
                ip_address=None,
                request_id="reclaim-not-found",
            )
        assert state.enrichments[failed.id].status == EnrichmentStatus.FAILED.value
        assert state.enrichments[failed.id].retry_claimed_at is None
        assert state.enrichments[failed.id].last_error_code == "EXTERNAL_PRODUCT_NOT_FOUND"

        # Subsequent retry when provider recovers succeeds cleanly
        provider.result = _make_external_result()
        recovered = await service.retry_enrichment(
            failed.id,
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="reclaim-ok",
        )
        assert recovered.status == EnrichmentStatus.PENDING
        assert recovered.retry_count == 2
