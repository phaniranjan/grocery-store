from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    TaxConfigurationUnconfirmedError,
    ValidationDomainError,
)
from app.core.security import UserRole
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.calculator import (
    PricableLineInput,
    calculate_basket_pricing,
    ensure_tax_configuration_confirmed,
)
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)
from app.modules.pricing_vat.schemas import (
    ProductPriceUpdateRequest,
    StoreSettingsUpdateRequest,
    TaxCategoryCreateRequest,
    TaxCategoryUpdateRequest,
)
from app.modules.pricing_vat.service import PricingVatService
from pydantic import ValidationError


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False
        self.rolled_back = False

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
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _MemoryState:
    def __init__(self, now: datetime) -> None:
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.store_settings: StoreSettingsModel | None = None
        self.audit_logs: list[AuditLogModel] = []
        self.now = now


class _MemoryPricingRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_tax_categories(self, *, active_only: bool = False) -> list[TaxCategoryModel]:
        rows = list(self._state.tax_categories.values())
        if active_only:
            rows = [r for r in rows if r.is_active]
        return sorted(rows, key=lambda r: (r.rate, r.code))

    async def get_tax_category_by_id(
        self, tax_category_id: UUID, *, for_update: bool = False
    ) -> TaxCategoryModel | None:
        _ = for_update
        return self._state.tax_categories.get(tax_category_id)

    async def get_tax_category_by_code(
        self, code: str, *, active_only: bool = False
    ) -> TaxCategoryModel | None:
        return next(
            (
                r
                for r in self._state.tax_categories.values()
                if r.code == code and (not active_only or r.is_active)
            ),
            None,
        )

    async def add_tax_category(self, category: TaxCategoryModel) -> TaxCategoryModel:
        self._state.tax_categories[category.id] = category
        return category

    async def get_product_with_inventory_for_update(
        self, product_id: UUID
    ) -> tuple[ProductModel, InventoryItemModel] | None:
        product = self._state.products.get(product_id)
        inventory = self._state.inventory.get(product_id)
        if product is None or inventory is None:
            return None
        return product, inventory

    async def get_store_settings(self, *, for_update: bool = False) -> StoreSettingsModel | None:
        _ = for_update
        return self._state.store_settings

    async def get_or_create_store_settings_for_update(self) -> StoreSettingsModel:
        if self._state.store_settings is None:
            self._state.store_settings = StoreSettingsModel(
                id=1,
                store_name="Grocery Store",
                min_order_eur=Decimal("0.00"),
                delivery_fee_eur=Decimal("0.00"),
                free_delivery_threshold_eur=None,
                collection_fee_eur=Decimal("0.00"),
                delivery_vat_mode=None,
                vat_rounding_mode=None,
                tax_config_confirmed=False,
                tax_confirmed_at=None,
                allowed_eircode_prefixes=[],
                updated_at=self._state.now,
            )
        return self._state.store_settings


class _MemoryAuditRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


def _build_service(state: _MemoryState) -> PricingVatService:
    return PricingVatService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        pricing_repo_factory=lambda _session: _MemoryPricingRepo(state),
        audit_repo_factory=lambda _session: _MemoryAuditRepo(state),
        clock=lambda: state.now,
    )


def _seed_tax_and_product(
    state: _MemoryState,
) -> tuple[TaxCategoryModel, TaxCategoryModel, ProductModel]:
    zero = TaxCategoryModel(
        id=uuid4(),
        code="ZERO",
        name="Zero Rated Food",
        rate=Decimal("0.0000"),
        is_active=True,
    )
    std = TaxCategoryModel(
        id=uuid4(),
        code="STANDARD_23",
        name="Standard 23%",
        rate=Decimal("0.2300"),
        is_active=True,
    )
    state.tax_categories[zero.id] = zero
    state.tax_categories[std.id] = std

    product = ProductModel(
        id=uuid4(),
        category_id=uuid4(),
        tax_category_id=zero.id,
        sku="COLA-CAN-330",
        barcode="539000000001",
        name="Sparkling Soda 330ml",
        slug="sparkling-soda-330ml",
        brand="FizzyCo",
        description="Canned beverage",
        pricing_unit="UNIT",
        unit_display_label="330ml",
        estimated_weight_grams=None,
        unit_price_incl_vat=Decimal("1.50"),
        compare_at_price=None,
        deposit_amount_eur=Decimal("0.00"),
        allergens=[],
        dietary_tags=[],
        image_url=None,
        is_age_restricted=False,
        is_active=True,
        created_at=state.now,
        updated_at=state.now,
    )
    inv = InventoryItemModel(
        product_id=product.id,
        on_hand_qty=Decimal("20.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("5.000"),
        version=1,
        updated_at=state.now,
    )
    state.products[product.id] = product
    state.inventory[product.id] = inv
    return zero, std, product


@pytest.mark.unit
def test_schemas_forbid_binary_floats() -> None:
    with pytest.raises(ValidationError):
        TaxCategoryCreateRequest(
            code="STANDARD_23",
            name="Standard",
            rate=0.23,  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        ProductPriceUpdateRequest(
            unit_price_incl_vat=1.99,  # type: ignore[arg-type]
            tax_category_id=uuid4(),
        )

    with pytest.raises(ValidationError):
        ProductPriceUpdateRequest(
            unit_price_incl_vat=Decimal("1.99"),
            deposit_amount_eur=0.15,  # type: ignore[arg-type]
            tax_category_id=uuid4(),
        )

    with pytest.raises(ValidationError):
        StoreSettingsUpdateRequest(delivery_fee_eur=4.99)  # type: ignore[arg-type]


@pytest.mark.unit
def test_calculate_basket_pricing_line_vs_bucket_rounding_and_drs() -> None:
    # Line 1 & Line 2: two 1.00 items at 23% VAT (line VAT: 0.19+0.19=0.38 vs bucket 2.00 -> 0.37)
    # Plus DRS deposit 0.15 x 4 = 0.60 which is 0% VAT and excluded from 1.00 promo discount.
    p1 = uuid4()
    p2 = uuid4()
    lines = [
        PricableLineInput(
            product_id=p1,
            ordered_qty=Decimal("1"),
            unit_price_incl_vat=Decimal("1.00"),
            deposit_amount_eur=Decimal("0.00"),
            tax_category_code="STANDARD_23",
            vat_rate=Decimal("0.2300"),
        ),
        PricableLineInput(
            product_id=p2,
            ordered_qty=Decimal("4"),
            unit_price_incl_vat=Decimal("0.25"),
            deposit_amount_eur=Decimal("0.15"),
            tax_category_code="STANDARD_23",
            vat_rate=Decimal("0.2300"),
        ),
    ]

    line_mode = calculate_basket_pricing(
        lines,
        discount_amount=Decimal("0.50"),
        delivery_fee_incl_vat=Decimal("0.00"),
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
        delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
    )
    # Discount 0.50 splits equally across 1.00 and 1.00 -> 0.25 each; DRS 0.60 untouched!
    assert line_mode.subtotal_incl_vat == Decimal("2.00")
    assert line_mode.discount_amount == Decimal("0.50")
    assert line_mode.deposit_total == Decimal("0.60")
    # Discounted merchandise = 0.75 + 0.75 = 1.50; each line: net = 0.75/1.23 = 0.61, vat = 0.14
    assert line_mode.lines[0].discount_allocated == Decimal("0.25")
    assert line_mode.lines[0].vat_amount == Decimal("0.14")
    assert line_mode.lines[1].deposit_amount == Decimal("0.60")
    assert line_mode.lines[1].vat_amount == Decimal("0.14")
    assert line_mode.lines[1].line_total == Decimal("1.35")
    assert line_mode.vat_total == Decimal("0.28")
    assert line_mode.total_amount == Decimal("2.10")

    # Bucket mode: bucket gross = 1.50 -> net = round(1.50/1.23) = 1.22, vat = 0.28.
    # Let's verify a pair where bucket vs line actually differs: 1.00 + 1.00 no discount at 23%
    line_unrounded = calculate_basket_pricing(
        lines,
        discount_amount=Decimal("0.00"),
        delivery_fee_incl_vat=Decimal("0.00"),
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
        delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
    )
    bucket_rounded = calculate_basket_pricing(
        lines,
        discount_amount=Decimal("0.00"),
        delivery_fee_incl_vat=Decimal("0.00"),
        vat_rounding_mode=VatRoundingMode.BUCKET_LEVEL,
        delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
    )
    assert line_unrounded.vat_total == Decimal("0.38")
    assert bucket_rounded.vat_total == Decimal("0.37")
    assert sum(line.vat_amount for line in bucket_rounded.lines) == Decimal("0.37")
    assert sum(line.net_amount for line in bucket_rounded.lines) == Decimal("1.63")
    assert bucket_rounded.total_amount == Decimal("2.60")


@pytest.mark.unit
def test_calculate_basket_pricing_drs_protected_on_100_percent_merchandise_discount() -> None:
    p1 = uuid4()
    lines = [
        PricableLineInput(
            product_id=p1,
            ordered_qty=Decimal("2"),
            unit_price_incl_vat=Decimal("1.50"),
            deposit_amount_eur=Decimal("0.25"),
            tax_category_code="STANDARD_23",
            vat_rate=Decimal("0.2300"),
        )
    ]

    result = calculate_basket_pricing(
        lines,
        discount_amount=Decimal("3.00"),
        delivery_fee_incl_vat=Decimal("0.00"),
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
        delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
    )
    assert result.subtotal_incl_vat == Decimal("3.00")
    assert result.discount_amount == Decimal("3.00")
    assert result.deposit_total == Decimal("0.50")
    assert result.vat_total == Decimal("0.00")
    assert result.total_amount == Decimal("0.50")

    with pytest.raises(ValidationDomainError):
        calculate_basket_pricing(
            lines,
            discount_amount=Decimal("3.01"),
            delivery_fee_incl_vat=Decimal("0.00"),
            vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
            delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
        )


@pytest.mark.unit
def test_delivery_vat_modes_standard_proportional_and_exempt() -> None:
    lines = [
        PricableLineInput(
            product_id=uuid4(),
            ordered_qty=Decimal("1"),
            unit_price_incl_vat=Decimal("10.00"),
            deposit_amount_eur=Decimal("0.50"),
            tax_category_code="ZERO",
            vat_rate=Decimal("0.0000"),
        ),
        PricableLineInput(
            product_id=uuid4(),
            ordered_qty=Decimal("1"),
            unit_price_incl_vat=Decimal("10.00"),
            deposit_amount_eur=Decimal("0.00"),
            tax_category_code="STANDARD_23",
            vat_rate=Decimal("0.2300"),
        ),
    ]

    exempt = calculate_basket_pricing(
        lines,
        delivery_fee_incl_vat=Decimal("5.00"),
        vat_rounding_mode=VatRoundingMode.BUCKET_LEVEL,
        delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
    )
    assert exempt.delivery_fee_vat == Decimal("0.00")
    assert exempt.vat_total == Decimal("1.87")

    standard = calculate_basket_pricing(
        lines,
        delivery_fee_incl_vat=Decimal("5.00"),
        vat_rounding_mode=VatRoundingMode.BUCKET_LEVEL,
        delivery_vat_mode=DeliveryVatMode.STANDARD_23,
        standard_23_rate=Decimal("0.2300"),
    )
    assert standard.delivery_fee_vat == Decimal("0.93")
    assert standard.vat_total == Decimal("2.80")

    # PROPORTIONAL: merchandise is 10.00 @ 0% and 10.00 @ 23% (DRS 0.50 excluded!)
    # Delivery 5.00 splits 2.50 @ 0% (vat 0.00) and 2.50 @ 23% (net 2.03, vat 0.47)
    proportional = calculate_basket_pricing(
        lines,
        delivery_fee_incl_vat=Decimal("5.00"),
        vat_rounding_mode=VatRoundingMode.BUCKET_LEVEL,
        delivery_vat_mode=DeliveryVatMode.PROPORTIONAL,
    )
    assert proportional.delivery_fee_vat == Decimal("0.47")
    assert proportional.vat_total == Decimal("2.34")

    # Missing DB-configured STANDARD_23 rate must fail instead of hardcoding 0.23
    with pytest.raises(ValidationDomainError, match="STANDARD_23"):
        calculate_basket_pricing(
            lines,
            delivery_fee_incl_vat=Decimal("5.00"),
            vat_rounding_mode=VatRoundingMode.BUCKET_LEVEL,
            delivery_vat_mode=DeliveryVatMode.STANDARD_23,
            standard_23_rate=None,
        )

    # PROPORTIONAL delivery VAT works even when delivery fee exceeds merchandise subtotal
    small_basket = [
        PricableLineInput(
            product_id=uuid4(),
            ordered_qty=Decimal("1"),
            unit_price_incl_vat=Decimal("2.00"),
            deposit_amount_eur=Decimal("0.00"),
            tax_category_code="STANDARD_23",
            vat_rate=Decimal("0.2300"),
        )
    ]
    high_fee_prop = calculate_basket_pricing(
        small_basket,
        delivery_fee_incl_vat=Decimal("4.99"),
        vat_rounding_mode=VatRoundingMode.BUCKET_LEVEL,
        delivery_vat_mode=DeliveryVatMode.PROPORTIONAL,
    )
    assert high_fee_prop.delivery_fee_vat == Decimal("0.93")
    assert high_fee_prop.total_amount == Decimal("6.99")


@pytest.mark.unit
def test_ensure_tax_configuration_confirmed_blocks_unconfirmed_settings() -> None:
    with pytest.raises(TaxConfigurationUnconfirmedError):
        ensure_tax_configuration_confirmed(None)

    unconfirmed = StoreSettingsModel(
        id=1,
        store_name="Grocery Store",
        delivery_vat_mode="ZERO_OR_EXEMPT",
        vat_rounding_mode="BUCKET_LEVEL",
        tax_config_confirmed=False,
    )
    with pytest.raises(TaxConfigurationUnconfirmedError):
        ensure_tax_configuration_confirmed(unconfirmed)

    confirmed = StoreSettingsModel(
        id=1,
        store_name="Grocery Store",
        delivery_vat_mode="PROPORTIONAL",
        vat_rounding_mode="BUCKET_LEVEL",
        tax_config_confirmed=True,
    )
    assert ensure_tax_configuration_confirmed(confirmed) == (
        VatRoundingMode.BUCKET_LEVEL,
        DeliveryVatMode.PROPORTIONAL,
    )


@pytest.mark.unit
async def test_service_tax_category_product_price_and_store_settings_lifecycle() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    state = _MemoryState(now=now)
    zero, std, product = _seed_tax_and_product(state)
    service = _build_service(state)
    admin_id = uuid4()
    manager_id = uuid4()

    # Duplicate tax category code fails with ConflictError
    with pytest.raises(ConflictError):
        await service.create_tax_category(
            TaxCategoryCreateRequest(code="zero", name="Dup", rate=Decimal("0.0000")),
            actor_user_id=admin_id,
            actor_role=UserRole.ADMIN,
            ip_address="127.0.0.1",
            request_id="req-1",
        )

    # Create 13.5% reduced VAT category
    reduced = await service.create_tax_category(
        TaxCategoryCreateRequest(
            code="REDUCED_13_5",
            name="Reduced 13.5%",
            rate=Decimal("0.1350"),
        ),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address="127.0.0.1",
        request_id="req-2",
    )
    assert reduced.rate == Decimal("0.1350")
    assert state.audit_logs[-1].action == "TAX_CATEGORY_CREATED"

    # Inactive tax category cannot be assigned to product price
    await service.update_tax_category(
        reduced.id,
        TaxCategoryUpdateRequest(is_active=False),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-3",
    )
    with pytest.raises(ValidationDomainError):
        await service.update_product_price(
            product.id,
            ProductPriceUpdateRequest(
                unit_price_incl_vat=Decimal("1.80"),
                compare_at_price=Decimal("2.00"),
                deposit_amount_eur=Decimal("0.15"),
                tax_category_id=reduced.id,
            ),
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address="127.0.0.1",
            request_id="req-4",
        )

    # Updating product price + DRS deposit + active STANDARD_23 tax category succeeds & audits
    updated_product = await service.update_product_price(
        product.id,
        ProductPriceUpdateRequest(
            unit_price_incl_vat=Decimal("1.80"),
            compare_at_price=Decimal("2.00"),
            deposit_amount_eur=Decimal("0.15"),
            tax_category_id=std.id,
        ),
        actor_user_id=manager_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address="127.0.0.1",
        request_id="req-5",
    )
    assert updated_product.unit_price_incl_vat == Decimal("1.80")
    assert updated_product.deposit_amount_eur == Decimal("0.15")
    assert updated_product.tax_category.code == "STANDARD_23"
    price_audit = state.audit_logs[-1]
    assert price_audit.action == "PRODUCT_PRICE_UPDATED"
    assert price_audit.before_state is not None
    assert price_audit.before_state["deposit_amount_eur"] == "0.00"
    assert price_audit.after_state is not None
    assert price_audit.after_state["deposit_amount_eur"] == "0.15"

    # Unconfirmed store settings default on fresh store
    initial_settings = await service.get_store_settings()
    assert initial_settings.tax_config_confirmed is False
    assert initial_settings.delivery_vat_mode is None
    assert initial_settings.vat_rounding_mode is None

    # Cannot confirm tax_config_confirmed without both delivery_vat_mode and vat_rounding_mode
    with pytest.raises(ValidationDomainError):
        await service.update_store_settings(
            StoreSettingsUpdateRequest(tax_config_confirmed=True),
            actor_user_id=admin_id,
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id="req-6",
        )

    # Quote must fail while unconfirmed
    with pytest.raises(TaxConfigurationUnconfirmedError):
        await service.quote_basket(
            [
                PricableLineInput(
                    product_id=product.id,
                    ordered_qty=Decimal("2"),
                    unit_price_incl_vat=product.unit_price_incl_vat,
                    deposit_amount_eur=product.deposit_amount_eur,
                    tax_category_code=std.code,
                    vat_rate=std.rate,
                )
            ]
        )

    # Partial update saves tentative fees/Eircodes without prematurely confirming taxes
    tentative = await service.update_store_settings(
        StoreSettingsUpdateRequest(
            min_order_eur=Decimal("20.00"),
            delivery_fee_eur=Decimal("4.99"),
            free_delivery_threshold_eur=Decimal("60.00"),
            allowed_eircode_prefixes=["d01", "D02", "d01"],
            vat_rounding_mode=VatRoundingMode.BUCKET_LEVEL,
        ),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-7",
    )
    assert tentative.tax_config_confirmed is False
    assert tentative.tax_confirmed_at is None
    assert tentative.allowed_eircode_prefixes == ["D01", "D02"]

    # Confirming tax settings unlocks quote_basket
    confirmed = await service.update_store_settings(
        StoreSettingsUpdateRequest(
            delivery_vat_mode=DeliveryVatMode.STANDARD_23,
            tax_config_confirmed=True,
        ),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-8",
    )
    assert confirmed.tax_config_confirmed is True
    assert confirmed.tax_confirmed_at == now

    quote = await service.quote_basket(
        [
            PricableLineInput(
                product_id=product.id,
                ordered_qty=Decimal("2"),
                unit_price_incl_vat=product.unit_price_incl_vat,
                deposit_amount_eur=product.deposit_amount_eur,
                tax_category_code=std.code,
                vat_rate=std.rate,
            )
        ],
        discount_amount=Decimal("0.60"),
    )
    # Merchandise: 2 * 1.80 = 3.60; after 0.60 discount = 3.00; DRS = 0.30; delivery fee = 4.99
    assert quote.subtotal_incl_vat == Decimal("3.60")
    assert quote.discount_amount == Decimal("0.60")
    assert quote.deposit_total == Decimal("0.30")
    assert quote.delivery_fee_incl_vat == Decimal("4.99")
    # 3.00 @ 23% VAT -> net 2.44, vat 0.56; delivery 4.99 @ 23% -> net 4.06, vat 0.93
    assert quote.delivery_fee_vat == Decimal("0.93")
    assert quote.vat_total == Decimal("1.49")
    assert quote.total_amount == Decimal("8.29")

    # Free delivery threshold suppresses delivery fee & VAT cleanly
    free_delivery_quote = await service.quote_basket(
        [
            PricableLineInput(
                product_id=product.id,
                ordered_qty=Decimal("40"),
                unit_price_incl_vat=product.unit_price_incl_vat,
                deposit_amount_eur=product.deposit_amount_eur,
                tax_category_code=std.code,
                vat_rate=std.rate,
            )
        ]
    )
    assert free_delivery_quote.delivery_fee_incl_vat == Decimal("0.00")
    assert free_delivery_quote.delivery_fee_vat == Decimal("0.00")

    # Unconfirming store tax config clears tax_confirmed_at and blocks quote_basket again
    unconfirmed_again = await service.update_store_settings(
        StoreSettingsUpdateRequest(tax_config_confirmed=False),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-unconfirm",
    )
    assert unconfirmed_again.tax_config_confirmed is False
    assert unconfirmed_again.tax_confirmed_at is None
    with pytest.raises(TaxConfigurationUnconfirmedError):
        await service.quote_basket(
            [
                PricableLineInput(
                    product_id=product.id,
                    ordered_qty=Decimal("1"),
                    unit_price_incl_vat=product.unit_price_incl_vat,
                    deposit_amount_eur=product.deposit_amount_eur,
                    tax_category_code=std.code,
                    vat_rate=std.rate,
                )
            ]
        )

    # Unknown product returns NotFoundError
    with pytest.raises(NotFoundError):
        await service.update_product_price(
            uuid4(),
            ProductPriceUpdateRequest(
                unit_price_incl_vat=Decimal("1.00"),
                tax_category_id=zero.id,
            ),
            actor_user_id=manager_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="req-9",
        )


@pytest.mark.unit
def test_calculate_basket_pricing_validates_unit_kg_and_drs_quantity_scale() -> None:
    # Valid UNIT integer with trailing .000 (as read from Numeric(10, 3)) computes exact DRS
    unit_ok = calculate_basket_pricing(
        [
            PricableLineInput(
                product_id=uuid4(),
                ordered_qty=Decimal("2.000"),
                unit_price_incl_vat=Decimal("1.50"),
                deposit_amount_eur=Decimal("0.15"),
                tax_category_code="STANDARD_23",
                vat_rate=Decimal("0.2300"),
                pricing_unit=PricingUnit.UNIT,
            )
        ],
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
        delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
    )
    assert unit_ok.deposit_total == Decimal("0.30")
    assert unit_ok.subtotal_incl_vat == Decimal("3.00")

    # Valid KG fractional weight up to 3 decimal places (grams) without DRS deposit
    kg_ok = calculate_basket_pricing(
        [
            PricableLineInput(
                product_id=uuid4(),
                ordered_qty=Decimal("1.255"),
                unit_price_incl_vat=Decimal("10.00"),
                deposit_amount_eur=Decimal("0.00"),
                tax_category_code="ZERO",
                vat_rate=Decimal("0.0000"),
                pricing_unit=PricingUnit.KG,
            )
        ],
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
        delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
    )
    assert kg_ok.subtotal_incl_vat == Decimal("12.55")
    assert kg_ok.deposit_total == Decimal("0.00")

    # Invalid fractional quantities on UNIT / DRS items must not be silently rounded
    for bad_qty in (Decimal("1.005"), Decimal("1.50"), Decimal("0.25")):
        with pytest.raises(ValidationDomainError, match="whole-number"):
            calculate_basket_pricing(
                [
                    PricableLineInput(
                        product_id=uuid4(),
                        ordered_qty=bad_qty,
                        unit_price_incl_vat=Decimal("1.50"),
                        deposit_amount_eur=Decimal("0.15"),
                        tax_category_code="STANDARD_23",
                        vat_rate=Decimal("0.2300"),
                        pricing_unit=PricingUnit.UNIT,
                    )
                ],
                vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
                delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
            )

    # Positive DRS deposit is forbidden on KG-priced items
    with pytest.raises(ValidationDomainError, match="DRS"):
        calculate_basket_pricing(
            [
                PricableLineInput(
                    product_id=uuid4(),
                    ordered_qty=Decimal("1.005"),
                    unit_price_incl_vat=Decimal("1.50"),
                    deposit_amount_eur=Decimal("0.15"),
                    tax_category_code="STANDARD_23",
                    vat_rate=Decimal("0.2300"),
                    pricing_unit=PricingUnit.KG,
                )
            ],
            vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
            delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
        )

    # KG quantities exceeding 3 decimal places or Numeric(10, 3) precision are rejected
    for bad_kg_qty in (Decimal("1.0005"), Decimal("0.1234"), Decimal("10000000.000")):
        with pytest.raises(ValidationDomainError, match="Numeric\\(10, 3\\)"):
            calculate_basket_pricing(
                [
                    PricableLineInput(
                        product_id=uuid4(),
                        ordered_qty=bad_kg_qty,
                        unit_price_incl_vat=Decimal("10.00"),
                        deposit_amount_eur=Decimal("0.00"),
                        tax_category_code="ZERO",
                        vat_rate=Decimal("0.0000"),
                        pricing_unit=PricingUnit.KG,
                    )
                ],
                vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
                delivery_vat_mode=DeliveryVatMode.ZERO_OR_EXEMPT,
            )


@pytest.mark.unit
async def test_changing_confirmed_tax_setting_invalidates_confirmation_until_reconfirmed() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 3, 13, 0, tzinfo=UTC)
    current_time = t0
    state = _MemoryState(now=t0)
    _, std, product = _seed_tax_and_product(state)
    service = PricingVatService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        pricing_repo_factory=lambda _session: _MemoryPricingRepo(state),
        audit_repo_factory=lambda _session: _MemoryAuditRepo(state),
        clock=lambda: current_time,
    )
    admin_id = uuid4()

    confirmed = await service.update_store_settings(
        StoreSettingsUpdateRequest(
            delivery_vat_mode=DeliveryVatMode.STANDARD_23,
            vat_rounding_mode=VatRoundingMode.BUCKET_LEVEL,
            tax_config_confirmed=True,
        ),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-c1",
    )
    assert confirmed.tax_config_confirmed is True
    assert confirmed.tax_confirmed_at == t0

    # Non-tax updates keep existing confirmation & timestamp intact
    current_time = t1
    fee_only = await service.update_store_settings(
        StoreSettingsUpdateRequest(delivery_fee_eur=Decimal("3.99")),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-c2",
    )
    assert fee_only.tax_config_confirmed is True
    assert fee_only.tax_confirmed_at == t0

    # Simultaneous change + tax_config_confirmed=True is rejected
    with pytest.raises(ValidationDomainError, match="reconfirming"):
        await service.update_store_settings(
            StoreSettingsUpdateRequest(
                delivery_vat_mode=DeliveryVatMode.PROPORTIONAL,
                tax_config_confirmed=True,
            ),
            actor_user_id=admin_id,
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id="req-c3",
        )

    # Changing delivery_vat_mode invalidates confirmation and blocks pricing
    changed_delivery_mode = await service.update_store_settings(
        StoreSettingsUpdateRequest(delivery_vat_mode=DeliveryVatMode.PROPORTIONAL),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-c4",
    )
    assert changed_delivery_mode.tax_config_confirmed is False
    assert changed_delivery_mode.tax_confirmed_at is None
    with pytest.raises(TaxConfigurationUnconfirmedError):
        await service.quote_basket(
            [
                PricableLineInput(
                    product_id=product.id,
                    ordered_qty=Decimal("1"),
                    unit_price_incl_vat=product.unit_price_incl_vat,
                    deposit_amount_eur=product.deposit_amount_eur,
                    tax_category_code=std.code,
                    vat_rate=std.rate,
                )
            ]
        )

    # Reconfirming unlocks pricing again, then changing vat_rounding_mode invalidates again
    reconfirmed = await service.update_store_settings(
        StoreSettingsUpdateRequest(tax_config_confirmed=True),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-c5",
    )
    assert reconfirmed.tax_config_confirmed is True
    assert reconfirmed.tax_confirmed_at == t1

    changed_rounding = await service.update_store_settings(
        StoreSettingsUpdateRequest(vat_rounding_mode=VatRoundingMode.LINE_LEVEL),
        actor_user_id=admin_id,
        actor_role=UserRole.ADMIN,
        ip_address=None,
        request_id="req-c6",
    )
    assert changed_rounding.tax_config_confirmed is False
    assert changed_rounding.tax_confirmed_at is None
    with pytest.raises(TaxConfigurationUnconfirmedError):
        await service.quote_basket(
            [
                PricableLineInput(
                    product_id=product.id,
                    ordered_qty=Decimal("1"),
                    unit_price_incl_vat=product.unit_price_incl_vat,
                    deposit_amount_eur=product.deposit_amount_eur,
                    tax_category_code=std.code,
                    vat_rate=std.rate,
                )
            ]
        )
