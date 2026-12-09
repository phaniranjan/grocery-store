from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from typing import cast
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.core.uow import UnitOfWork
from app.main import create_app
from app.modules.audit.models import AuditLogModel
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.catalogue.dependencies import get_catalogue_service
from app.modules.catalogue.enrichment.dependencies import get_catalogue_enrichment_service
from app.modules.catalogue.enrichment.models_domain import (
    OFF_DATABASE_ATTRIBUTION,
    OFF_DATABASE_LICENSE,
    OFF_PROVIDER_NAME,
    EnrichableFieldName,
    EnrichmentFieldValidationStatus,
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
from app.modules.catalogue.enrichment.service import CatalogueEnrichmentService
from app.modules.catalogue.models import CatalogueMediaAssetModel, CategoryModel, ProductModel
from app.modules.catalogue.repository import CatalogueRepository
from app.modules.catalogue.schemas import ProductSortOrder
from app.modules.catalogue.service import CatalogueService
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import TaxCategoryModel
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.api


class _FakeUoW:
    def __init__(self) -> None:
        self.session: AsyncSession = cast(AsyncSession, None)

    async def __aenter__(self) -> "_FakeUoW":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class _MemoryState:
    def __init__(self) -> None:
        now = datetime.now(UTC)
        self.now = now
        self.users: dict[UUID, UserModel] = {}
        self.categories: dict[UUID, CategoryModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.enrichments: dict[UUID, CatalogueEnrichmentModel] = {}
        self.fields: dict[UUID, list[CatalogueEnrichmentFieldModel]] = {}
        self.media_assets: dict[UUID, CatalogueMediaAssetModel] = {}
        self.audit_logs: list[AuditLogModel] = []


class _FakeAuthService:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        user = self._state.users[user_id]
        return AuthenticatedUserResponse(
            id=user.id,
            email=user.email,
            role=UserRole(user.role),
            is_active=user.is_active,
            email_verified_at=None,
            created_at=self._state.now,
        )


class _MemoryCatalogueRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_categories(self, *, include_inactive: bool = False) -> list[CategoryModel]:
        _ = include_inactive
        return list(self._state.categories.values())

    async def list_products(
        self,
        *,
        q: str | None,
        category_ids: list[UUID] | None,
        dietary: list[str] | None,
        in_stock_only: bool,
        sort: ProductSortOrder,
        limit: int,
        offset: int,
        include_inactive: bool = False,
        is_active: bool | None = None,
        tax_category_id: UUID | None = None,
    ) -> tuple[list[tuple[ProductModel, TaxCategoryModel, InventoryItemModel]], int]:
        _ = (
            q,
            category_ids,
            dietary,
            in_stock_only,
            sort,
            limit,
            offset,
            include_inactive,
            is_active,
            tax_category_id,
        )
        rows = [
            (
                p,
                self._state.tax_categories[p.tax_category_id],
                self._state.inventory[p.id],
            )
            for p in self._state.products.values()
        ]
        return rows, len(rows)

    async def get_product_detail(
        self,
        product_id: UUID,
        *,
        include_inactive: bool = False,
        for_update: bool = False,
    ) -> tuple[ProductModel, TaxCategoryModel, InventoryItemModel] | None:
        _ = (include_inactive, for_update)
        p = self._state.products.get(product_id)
        if p is None:
            return None
        return p, self._state.tax_categories[p.tax_category_id], self._state.inventory[p.id]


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
                row.status = "SUPERSEDED"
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
            term = search.lower()
            rows = [r for r in rows if term in r.barcode.lower()]
        total = len(rows)
        offset = (page - 1) * page_size
        return [
            (r, self._state.products.get(r.product_id) if r.product_id else None)
            for r in rows[offset : offset + page_size]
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
        return set()


class _MemoryAuditRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _FakeProvider:
    provider_name = OFF_PROVIDER_NAME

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
                EnrichableFieldName.NAME: NormalizedFieldResult(
                    "Kerrygold Butter 250g", EnrichmentFieldValidationStatus.VALID
                ),
                EnrichableFieldName.BRAND: NormalizedFieldResult(
                    "Kerrygold", EnrichmentFieldValidationStatus.VALID
                ),
                EnrichableFieldName.DESCRIPTION: NormalizedFieldResult(
                    "Irish salted creamery butter", EnrichmentFieldValidationStatus.VALID
                ),
                EnrichableFieldName.INGREDIENTS_TEXT: NormalizedFieldResult(
                    "Pasteurised Cream (Milk), Salt.", EnrichmentFieldValidationStatus.VALID
                ),
                EnrichableFieldName.ALLERGENS: NormalizedFieldResult(
                    ["Milk"], EnrichmentFieldValidationStatus.VALID
                ),
                EnrichableFieldName.DIETARY_TAGS: NormalizedFieldResult(
                    ["Vegetarian"], EnrichmentFieldValidationStatus.VALID
                ),
                EnrichableFieldName.NUTRITION_INFO: NormalizedFieldResult(
                    {"source_basis": "100g", "per_100": {"fat_g": "82"}},
                    EnrichmentFieldValidationStatus.VALID,
                ),
                EnrichableFieldName.IMAGE: NormalizedFieldResult(
                    None, EnrichmentFieldValidationStatus.MISSING
                ),
            },
        )
        return ProviderLookupResult(
            outcome=ProviderLookupOutcome.FOUND,
            product=ext,
            sanitized_raw_snapshot={"code": barcode, "product_name": "Kerrygold Butter 250g"},
        )


def _setup_app() -> tuple[object, _MemoryState, dict[UserRole, str], UUID]:
    settings = Settings()
    state = _MemoryState()

    manager_id = uuid4()
    picker_id = uuid4()
    customer_id = uuid4()
    for uid, email, role in (
        (manager_id, "manager@store.ie", UserRole.STORE_MANAGER),
        (picker_id, "picker@store.ie", UserRole.PICKER_STAFF),
        (customer_id, "customer@store.ie", UserRole.CUSTOMER),
    ):
        state.users[uid] = UserModel(
            id=uid, email=email, password_hash="x", role=role.value, is_active=True
        )

    cat_id = uuid4()
    tax_id = uuid4()
    state.categories[cat_id] = CategoryModel(
        id=cat_id, name="Dairy", slug="dairy", sort_order=1, is_active=True
    )
    state.tax_categories[tax_id] = TaxCategoryModel(
        id=tax_id, code="STD_23", name="Standard VAT", rate=Decimal("23.0000"), is_active=True
    )
    prod_id = uuid4()
    state.products[prod_id] = ProductModel(
        id=prod_id,
        category_id=cat_id,
        tax_category_id=tax_id,
        sku="BUTTER-250",
        barcode="5391516590013",
        name="Butter 250g",
        slug="butter-250g",
        brand=None,
        description=None,
        pricing_unit="UNIT",
        unit_display_label="250g",
        estimated_weight_grams=None,
        unit_price_incl_vat=Decimal("3.49"),
        compare_at_price=None,
        deposit_amount_eur=Decimal("0.00"),
        allergens=[],
        dietary_tags=[],
        image_url=None,
        image_media_id=None,
        is_age_restricted=False,
        is_active=True,
        created_at=state.now,
        updated_at=state.now,
        ingredients_text=None,
        nutrition_info=None,
    )
    state.inventory[prod_id] = InventoryItemModel(
        product_id=prod_id,
        on_hand_qty=Decimal("20.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("5.000"),
        version=1,
        updated_at=state.now,
    )

    catalogue_service = CatalogueService(
        uow_factory=lambda: cast(UnitOfWork, _FakeUoW()),
        catalogue_repo_factory=lambda _s: cast(CatalogueRepository, _MemoryCatalogueRepo(state)),
        audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
        clock=lambda: state.now,
    )
    enrichment_service = CatalogueEnrichmentService(
        uow_factory=lambda: cast(UnitOfWork, _FakeUoW()),
        provider=_FakeProvider(),
        repo_factory=lambda _s: _MemoryEnrichmentRepo(state),
        audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
        clock=lambda: state.now,
    )

    app = create_app(settings)
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(state)
    app.dependency_overrides[get_catalogue_service] = lambda: catalogue_service
    app.dependency_overrides[get_catalogue_enrichment_service] = lambda: enrichment_service

    tokens = {
        role: create_access_token(subject=str(uid), role=role, settings=settings, now=state.now)
        for uid, role in (
            (manager_id, UserRole.STORE_MANAGER),
            (picker_id, UserRole.PICKER_STAFF),
            (customer_id, UserRole.CUSTOMER),
        )
    }
    return app, state, tokens, prod_id


@pytest.mark.asyncio
async def test_enrichment_api_rbac_staging_customer_isolation_and_partial_approval() -> None:
    app, _state, tokens, prod_id = _setup_app()
    transport = ASGITransport(app=app)  # type: ignore[arg-type]

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Unauthenticated is rejected with 401
        unauth_res = await client.post(
            "/api/v1/admin/catalogue/enrichments",
            json={"barcode": "5391516590013"},
        )
        assert unauth_res.status_code == 401

        for role in (UserRole.CUSTOMER, UserRole.PICKER_STAFF):
            res = await client.post(
                "/api/v1/admin/catalogue/enrichments",
                json={"barcode": "5391516590013"},
                headers={"Authorization": f"Bearer {tokens[role]}"},
            )
            assert res.status_code == 403

        stage_res = await client.post(
            "/api/v1/admin/catalogue/enrichments",
            json={"barcode": "5391516590013"},
            headers={"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"},
        )
        assert stage_res.status_code == 201
        staged_body = stage_res.json()
        assert staged_body["status"] == "PENDING"
        assert "raw_snapshot" not in staged_body
        enrichment_id = staged_body["id"]

        cust_prod_before = await client.get(f"/api/v1/products/{prod_id}")
        assert cust_prod_before.status_code == 200
        assert cust_prod_before.json()["brand"] is None
        assert cust_prod_before.json()["ingredients_text"] is None
        assert cust_prod_before.json()["nutrition_info"] is None

        queue_res = await client.get(
            "/api/v1/admin/catalogue/enrichments?status=PENDING&page=1&page_size=10",
            headers={"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"},
        )
        assert queue_res.status_code == 200
        assert queue_res.json()["total"] == 1

        review_res = await client.post(
            f"/api/v1/admin/catalogue/enrichments/{enrichment_id}/review",
            json={
                "decisions": [
                    {"field_name": "brand", "decision": "APPROVE"},
                    {"field_name": "ingredients_text", "decision": "APPROVE"},
                    {"field_name": "name", "decision": "REJECT"},
                ]
            },
            headers={"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"},
        )
        assert review_res.status_code == 200
        assert review_res.json()["status"] == "PARTIALLY_APPROVED"

        cust_prod_after = await client.get(f"/api/v1/products/{prod_id}")
        assert cust_prod_after.status_code == 200
        after_data = cust_prod_after.json()
        assert after_data["name"] == "Butter 250g"
        assert after_data["brand"] == "Kerrygold"
        assert after_data["ingredients_text"] == "Pasteurised Cream (Milk), Salt."
        assert after_data["nutrition_info"] is None

        # Detail endpoint returns fields without raw_snapshot
        detail_res = await client.get(
            f"/api/v1/admin/catalogue/enrichments/{enrichment_id}",
            headers={"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"},
        )
        assert detail_res.status_code == 200
        assert "raw_snapshot" not in detail_res.json()
        assert len(detail_res.json()["fields"]) == len(EnrichableFieldName)

        # Approving a MISSING field is rejected with 422
        invalid_res = await client.post(
            f"/api/v1/admin/catalogue/enrichments/{enrichment_id}/review",
            json={"decisions": [{"field_name": "image", "decision": "APPROVE"}]},
            headers={"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"},
        )
        assert invalid_res.status_code == 422

        # Duplicate identical approval succeeds idempotently
        dup_res = await client.post(
            f"/api/v1/admin/catalogue/enrichments/{enrichment_id}/review",
            json={"decisions": [{"field_name": "brand", "decision": "APPROVE"}]},
            headers={"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"},
        )
        assert dup_res.status_code == 200
