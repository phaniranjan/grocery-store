from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import InsufficientStockError, NotFoundError, ValidationDomainError
from app.modules.cart.models import CartItemModel, CartModel
from app.modules.cart.repository import HydratedCartRow, ProductBundle
from app.modules.cart.schemas import (
    CartItemAddRequest,
    CartItemUpdateRequest,
    CartItemWarningCode,
    CartMergeItemRequest,
    CartMergeNoticeCode,
    CartMergeRequest,
)
from app.modules.cart.service import CartService
from app.modules.catalogue.models import CategoryModel, PricingUnit, ProductModel
from app.modules.customers.models import CustomerProfileModel, SubstitutionPreference
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False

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
        return None


class _MemoryCartState:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.profiles: dict[UUID, CustomerProfileModel] = {}
        self.categories: dict[UUID, CategoryModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.carts: dict[UUID, CartModel] = {}
        self.cart_items: dict[tuple[UUID, UUID], CartItemModel] = {}
        self.store_settings: StoreSettingsModel | None = None


class _MemoryCartRepo:
    def __init__(self, state: _MemoryCartState) -> None:
        self._state = state

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        return self._state.profiles.get(user_id)

    async def get_cart_by_customer_id(
        self,
        customer_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartModel | None:
        _ = for_update
        return self._state.carts.get(customer_id)

    async def get_or_create_cart_for_update(
        self,
        customer_id: UUID,
        *,
        updated_at: datetime,
    ) -> CartModel:
        existing = self._state.carts.get(customer_id)
        if existing is not None:
            return existing
        cart = CartModel(
            id=uuid4(), customer_id=customer_id, promo_code=None, updated_at=updated_at
        )
        self._state.carts[customer_id] = cart
        return cart

    async def list_cart_items_hydrated(
        self,
        cart_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[HydratedCartRow]:
        _ = for_update
        rows: list[HydratedCartRow] = []
        matching = [item for item in self._state.cart_items.values() if item.cart_id == cart_id]
        matching.sort(key=lambda item: (item.created_at, str(item.id)))
        for item in matching:
            bundle = await self.get_product_bundle(item.product_id)
            if bundle is None:
                continue
            product, category, tax_cat, inv = bundle
            rows.append((item, product, category, tax_cat, inv))
        return rows

    async def get_cart_item(
        self,
        cart_id: UUID,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> CartItemModel | None:
        _ = for_update
        return self._state.cart_items.get((cart_id, product_id))

    async def add_cart_item(self, item: CartItemModel) -> CartItemModel:
        if item.id is None:
            item.id = uuid4()
        self._state.cart_items[(item.cart_id, item.product_id)] = item
        return item

    async def delete_cart_item(self, item: CartItemModel) -> None:
        self._state.cart_items.pop((item.cart_id, item.product_id), None)

    async def clear_cart_items(self, cart_id: UUID) -> int:
        keys = [k for k in self._state.cart_items if k[0] == cart_id]
        for key in keys:
            del self._state.cart_items[key]
        return len(keys)

    async def get_product_bundle(self, product_id: UUID) -> ProductBundle | None:
        product = self._state.products.get(product_id)
        if product is None:
            return None
        category = self._state.categories.get(product.category_id)
        tax_cat = self._state.tax_categories.get(product.tax_category_id)
        inv = self._state.inventory.get(product.id)
        if category is None or tax_cat is None or inv is None:
            return None
        return product, category, tax_cat, inv

    async def get_product_bundles(self, product_ids: Sequence[UUID]) -> dict[UUID, ProductBundle]:
        result: dict[UUID, ProductBundle] = {}
        for pid in product_ids:
            bundle = await self.get_product_bundle(pid)
            if bundle is not None:
                result[pid] = bundle
        return result

    async def get_store_settings(self) -> StoreSettingsModel | None:
        return self._state.store_settings

    async def get_tax_category_by_code(
        self,
        code: str,
        *,
        active_only: bool = True,
    ) -> TaxCategoryModel | None:
        for cat in self._state.tax_categories.values():
            if cat.code == code and (not active_only or cat.is_active):
                return cat
        return None


def _seed_state(now: datetime) -> tuple[_MemoryCartState, UUID, UUID, UUID, UUID]:
    state = _MemoryCartState(now)
    user_id = uuid4()
    customer_id = uuid4()
    state.profiles[user_id] = CustomerProfileModel(
        id=customer_id,
        user_id=user_id,
        first_name="Aoife",
        last_name="Byrne",
        phone="+353871234567",
        default_substitution_pref=SubstitutionPreference.REFUND.value,
        marketing_opt_in=False,
        created_at=now,
        updated_at=now,
    )

    cat_id = uuid4()
    state.categories[cat_id] = CategoryModel(
        id=cat_id,
        name="Fresh Produce",
        slug="fresh-produce",
        sort_order=1,
        is_active=True,
        created_at=now,
    )

    zero_tax_id = uuid4()
    std_tax_id = uuid4()
    state.tax_categories[zero_tax_id] = TaxCategoryModel(
        id=zero_tax_id,
        code="ZERO_0",
        name="Zero VAT",
        rate=Decimal("0.0000"),
        is_active=True,
    )
    state.tax_categories[std_tax_id] = TaxCategoryModel(
        id=std_tax_id,
        code="STANDARD_23",
        name="Standard 23%",
        rate=Decimal("0.2300"),
        is_active=True,
    )

    apples_id = uuid4()
    water_id = uuid4()
    state.products[apples_id] = ProductModel(
        id=apples_id,
        category_id=cat_id,
        tax_category_id=zero_tax_id,
        sku="APL-KG-1",
        name="Irish Apples",
        slug="irish-apples",
        pricing_unit=PricingUnit.KG.value,
        unit_display_label="1 kg",
        unit_price_incl_vat=Decimal("3.00"),
        deposit_amount_eur=Decimal("0.00"),
        allergens=[],
        dietary_tags=["vegan"],
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.inventory[apples_id] = InventoryItemModel(
        product_id=apples_id,
        on_hand_qty=Decimal("5.000"),
        reserved_qty=Decimal("1.000"),
        low_stock_threshold=Decimal("2.000"),
        updated_at=now,
    )

    state.products[water_id] = ProductModel(
        id=water_id,
        category_id=cat_id,
        tax_category_id=std_tax_id,
        sku="WTR-UNIT-1",
        name="Ballygowan Water",
        slug="ballygowan-water",
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="500ml",
        unit_price_incl_vat=Decimal("1.23"),
        deposit_amount_eur=Decimal("0.15"),
        allergens=[],
        dietary_tags=[],
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.inventory[water_id] = InventoryItemModel(
        product_id=water_id,
        on_hand_qty=Decimal("4.000"),
        reserved_qty=Decimal("1.000"),
        low_stock_threshold=Decimal("1.000"),
        updated_at=now,
    )

    return state, user_id, apples_id, water_id, zero_tax_id


@pytest.mark.unit
async def test_add_update_and_hydrate_cart_with_live_pricing_and_snapshots() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state, user_id, apples_id, water_id, _ = _seed_state(now)
    state.store_settings = StoreSettingsModel(
        id=1,
        store_name="Dublin Fresh",
        min_order_eur=Decimal("0.00"),
        delivery_fee_eur=Decimal("5.00"),
        collection_fee_eur=Decimal("0.00"),
        delivery_vat_mode=DeliveryVatMode.STANDARD_23.value,
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL.value,
        tax_config_confirmed=True,
        tax_confirmed_at=now,
        allowed_eircode_prefixes=["D02"],
        updated_at=now,
    )

    service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _session: _MemoryCartRepo(state),
        clock=lambda: now,
    )

    empty = await service.get_cart(user_id)
    assert empty.id is None
    assert empty.items == []
    assert empty.vat_total == Decimal("0.00")
    assert empty.tax_config_confirmed is True

    # Add 1.250 kg apples (defaults to customer profile pref: REFUND) and 2 bottles water
    cart = await service.add_item(
        user_id,
        CartItemAddRequest(product_id=apples_id, quantity=Decimal("1.250")),
    )
    assert cart.items[0].substitution_pref == SubstitutionPreference.REFUND
    assert cart.items[0].unit_price_snapshot_eur == Decimal("3.00")
    assert cart.items[0].line_subtotal_incl_vat == Decimal("3.75")

    cart = await service.add_item(
        user_id,
        CartItemAddRequest(
            product_id=water_id,
            quantity=Decimal("2"),
            substitution_pref=SubstitutionPreference.ALLOW_SIMILAR,
        ),
    )
    assert cart.item_count == 2
    assert cart.subtotal_incl_vat == Decimal("6.21")  # 3.75 + 2.46
    assert cart.deposit_total == Decimal("0.30")  # 2 * 0.15 DRS (0% VAT)
    assert cart.vat_total == Decimal("0.46")  # 2.46 / 1.23 = 2.00 net -> 0.46 VAT
    assert cart.estimated_total_incl_vat == Decimal("6.51")

    # Simulate Admin price rise + DRS rise + stock drop after addition
    state.products[apples_id].unit_price_incl_vat = Decimal("3.60")
    state.products[water_id].deposit_amount_eur = Decimal("0.25")
    state.inventory[water_id].on_hand_qty = Decimal("2.000")  # available = 1.000 < 2

    hydrated = await service.get_cart(user_id)
    assert hydrated.has_warnings is True
    assert hydrated.has_price_changes is True
    assert hydrated.has_stock_issues is True

    apples_line = next(i for i in hydrated.items if i.product_id == apples_id)
    assert apples_line.unit_price_snapshot_eur == Decimal("3.00")
    assert apples_line.unit_price_incl_vat == Decimal("3.60")
    assert apples_line.unit_price_delta_eur == Decimal("0.60")
    assert apples_line.price_changed is True
    assert any(w.code == CartItemWarningCode.PRICE_CHANGED for w in apples_line.warnings)

    # Updating only substitution_pref must preserve unseen price snapshot warnings
    pref_only = await service.update_item(
        user_id,
        apples_id,
        CartItemUpdateRequest(substitution_pref=SubstitutionPreference.ALLOW_SIMILAR),
    )
    apples_after_pref = next(i for i in pref_only.items if i.product_id == apples_id)
    assert apples_after_pref.substitution_pref == SubstitutionPreference.ALLOW_SIMILAR
    assert apples_after_pref.price_changed is True

    water_line = next(i for i in hydrated.items if i.product_id == water_id)
    assert water_line.deposit_changed is True
    assert water_line.insufficient_stock is True
    assert {w.code for w in water_line.warnings} == {
        CartItemWarningCode.DEPOSIT_CHANGED,
        CartItemWarningCode.INSUFFICIENT_STOCK,
    }


@pytest.mark.unit
async def test_quantity_stock_and_eligibility_validation_errors() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state, user_id, apples_id, water_id, _ = _seed_state(now)
    service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _session: _MemoryCartRepo(state),
        clock=lambda: now,
    )

    with pytest.raises(ValidationDomainError) as fractional_unit:
        await service.add_item(
            user_id,
            CartItemAddRequest(product_id=water_id, quantity=Decimal("1.500")),
        )
    assert fractional_unit.value.code == "INVALID_QUANTITY"

    with pytest.raises(InsufficientStockError) as over_stock:
        await service.add_item(
            user_id,
            CartItemAddRequest(product_id=water_id, quantity=Decimal("5")),
        )
    assert over_stock.value.code == "INSUFFICIENT_STOCK"
    assert over_stock.value.details[0]["available_qty"] == "3.000"

    await service.add_item(user_id, CartItemAddRequest(product_id=apples_id, quantity=Decimal("3")))
    with pytest.raises(InsufficientStockError) as increment_over:
        await service.add_item(
            user_id,
            CartItemAddRequest(product_id=apples_id, quantity=Decimal("1.500")),
        )
    assert increment_over.value.code == "INSUFFICIENT_STOCK"

    state.products[water_id].is_active = False
    with pytest.raises(ValidationDomainError) as inactive_err:
        await service.add_item(
            user_id,
            CartItemAddRequest(product_id=water_id, quantity=Decimal("1")),
        )
    assert inactive_err.value.code == "PRODUCT_INACTIVE"

    with pytest.raises(NotFoundError) as unknown_prod:
        await service.add_item(
            user_id,
            CartItemAddRequest(product_id=uuid4(), quantity=Decimal("1")),
        )
    assert unknown_prod.value.code == "PRODUCT_NOT_FOUND"

    # Unconfirmed store tax settings leave vat_total=None without blocking cart totals
    cart = await service.get_cart(user_id)
    assert cart.tax_config_confirmed is False
    assert cart.vat_total is None
    assert cart.subtotal_incl_vat == Decimal("9.00")


@pytest.mark.unit
async def test_guest_cart_merge_deduplicates_caps_stock_and_skips_unavailable() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state, user_id, apples_id, water_id, zero_tax_id = _seed_state(now)
    cat_id = next(iter(state.categories))

    oos_id = uuid4()
    inactive_id = uuid4()
    unknown_id = uuid4()
    state.products[oos_id] = ProductModel(
        id=oos_id,
        category_id=cat_id,
        tax_category_id=zero_tax_id,
        sku="OOS-1",
        name="Sold Out Bread",
        slug="sold-out-bread",
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="800g",
        unit_price_incl_vat=Decimal("2.00"),
        deposit_amount_eur=Decimal("0.00"),
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.inventory[oos_id] = InventoryItemModel(
        product_id=oos_id,
        on_hand_qty=Decimal("0.000"),
        reserved_qty=Decimal("0.000"),
        updated_at=now,
    )
    state.products[inactive_id] = ProductModel(
        id=inactive_id,
        category_id=cat_id,
        tax_category_id=zero_tax_id,
        sku="INACT-1",
        name="Seasonal Cake",
        slug="seasonal-cake",
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="1 pack",
        unit_price_incl_vat=Decimal("4.50"),
        deposit_amount_eur=Decimal("0.00"),
        is_active=False,
        created_at=now,
        updated_at=now,
    )
    state.inventory[inactive_id] = InventoryItemModel(
        product_id=inactive_id,
        on_hand_qty=Decimal("10.000"),
        reserved_qty=Decimal("0.000"),
        updated_at=now,
    )

    service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _session: _MemoryCartRepo(state),
        clock=lambda: now,
    )

    # Pre-seed 1 water in DB cart (3 available total)
    await service.add_item(user_id, CartItemAddRequest(product_id=water_id, quantity=Decimal("1")))

    merged = await service.merge_guest_items(
        user_id,
        CartMergeRequest(
            items=[
                CartMergeItemRequest(product_id=apples_id, quantity=Decimal("1.000")),
                CartMergeItemRequest(product_id=apples_id, quantity=Decimal("0.500")),
                CartMergeItemRequest(product_id=water_id, quantity=Decimal("5")),
                CartMergeItemRequest(product_id=oos_id, quantity=Decimal("1")),
                CartMergeItemRequest(product_id=inactive_id, quantity=Decimal("1")),
                CartMergeItemRequest(product_id=unknown_id, quantity=Decimal("1")),
            ]
        ),
    )

    notices_by_pid = {n.product_id: n for n in merged.notices}
    assert notices_by_pid[apples_id].code == CartMergeNoticeCode.MERGED
    assert notices_by_pid[apples_id].applied_quantity == Decimal("1.500")
    assert notices_by_pid[water_id].code == CartMergeNoticeCode.CAPPED_TO_STOCK
    assert notices_by_pid[water_id].applied_quantity == Decimal("2.000")
    assert notices_by_pid[oos_id].code == CartMergeNoticeCode.OUT_OF_STOCK_SKIPPED
    assert notices_by_pid[inactive_id].code == CartMergeNoticeCode.PRODUCT_UNAVAILABLE_SKIPPED
    assert notices_by_pid[unknown_id].code == CartMergeNoticeCode.PRODUCT_UNAVAILABLE_SKIPPED

    water_final = next(i for i in merged.cart.items if i.product_id == water_id)
    assert water_final.quantity == Decimal("3.000")


@pytest.mark.unit
async def test_advisory_cart_stock_allows_concurrent_shoppers_without_reserving() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state, user_1, _, water_id, _ = _seed_state(now)
    user_2 = uuid4()
    state.profiles[user_2] = CustomerProfileModel(
        id=uuid4(),
        user_id=user_2,
        first_name="Liam",
        last_name="Doyle",
        phone="+353871234568",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
        created_at=now,
        updated_at=now,
    )

    service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _session: _MemoryCartRepo(state),
        clock=lambda: now,
    )

    cart_1 = await service.add_item(
        user_1,
        CartItemAddRequest(product_id=water_id, quantity=Decimal("3")),
    )
    cart_2 = await service.add_item(
        user_2,
        CartItemAddRequest(product_id=water_id, quantity=Decimal("3")),
    )

    assert cart_1.availability_advisory is True
    assert cart_2.availability_advisory is True
    assert state.inventory[water_id].reserved_qty == Decimal("1.000")


@pytest.mark.unit
async def test_guest_merge_rejects_aggregate_overflow_and_unrounded_precision() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state, user_id, apples_id, _, _ = _seed_state(now)
    service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _session: _MemoryCartRepo(state),
        clock=lambda: now,
    )

    # Combined guest sum exceeding Numeric(10, 3) max (9999999.999) must fail without overflow
    with pytest.raises(ValidationDomainError) as overflow_err:
        await service.merge_guest_items(
            user_id,
            CartMergeRequest(
                items=[
                    CartMergeItemRequest(product_id=apples_id, quantity=Decimal("9999999.000")),
                    CartMergeItemRequest(product_id=apples_id, quantity=Decimal("1.000")),
                ]
            ),
        )
    assert overflow_err.value.code == "INVALID_QUANTITY"

    # Unquantized >3-decimal quantity constructed directly must be rejected without rounding
    raw_bad_req = CartMergeRequest.model_construct(
        items=[CartMergeItemRequest.model_construct(product_id=uuid4(), quantity=Decimal("1.0004"))]
    )
    with pytest.raises(ValidationDomainError) as scale_err:
        await service.merge_guest_items(user_id, raw_bad_req)
    assert scale_err.value.code == "INVALID_QUANTITY"

    # Exact Numeric(10, 3) max boundary (9999999.000 + 0.999) validates and caps cleanly
    boundary = await service.merge_guest_items(
        user_id,
        CartMergeRequest(
            items=[
                CartMergeItemRequest(product_id=apples_id, quantity=Decimal("9999999.000")),
                CartMergeItemRequest(product_id=apples_id, quantity=Decimal("0.999")),
            ]
        ),
    )
    assert boundary.notices[0].code == CartMergeNoticeCode.CAPPED_TO_STOCK
    assert boundary.notices[0].requested_quantity == Decimal("9999999.999")
    assert boundary.notices[0].applied_quantity == Decimal("4.000")

    # Combined existing cart qty + guest qty > Numeric(10, 3) max must fail cleanly
    cart = next(iter(state.carts.values()))
    state.cart_items[(cart.id, apples_id)].quantity = Decimal("9999999.000")
    with pytest.raises(ValidationDomainError) as combined_overflow:
        await service.merge_guest_items(
            user_id,
            CartMergeRequest(
                items=[CartMergeItemRequest(product_id=apples_id, quantity=Decimal("1.000"))]
            ),
        )
    assert combined_overflow.value.code == "INVALID_QUANTITY"


@pytest.mark.unit
async def test_quantity_update_acknowledges_price_change_while_pref_update_preserves_snapshot() -> (
    None
):
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state, user_id, apples_id, _, _ = _seed_state(now)
    service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _session: _MemoryCartRepo(state),
        clock=lambda: now,
    )

    await service.add_item(
        user_id,
        CartItemAddRequest(product_id=apples_id, quantity=Decimal("1.000")),
    )
    state.products[apples_id].unit_price_incl_vat = Decimal("3.50")

    # Substitution-only update retains previous snapshot and PRICE_CHANGED warning
    pref_updated = await service.update_item(
        user_id,
        apples_id,
        CartItemUpdateRequest(substitution_pref=SubstitutionPreference.ALLOW_SIMILAR),
    )
    assert pref_updated.items[0].unit_price_snapshot_eur == Decimal("3.00")
    assert pref_updated.items[0].price_changed is True

    # Changing quantity refreshes snapshot to acknowledge the live price
    qty_updated = await service.update_item(
        user_id,
        apples_id,
        CartItemUpdateRequest(quantity=Decimal("2.000")),
    )
    assert qty_updated.items[0].unit_price_snapshot_eur == Decimal("3.50")
    assert qty_updated.items[0].price_changed is False
    assert qty_updated.has_price_changes is False
