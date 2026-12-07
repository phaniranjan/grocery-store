from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.money import ZERO_EUR, quantize_eur
from app.core.security import UserRole
from app.modules.audit.models import AuditLogModel
from app.modules.cart.models import CartItemModel, CartModel
from app.modules.cart.repository import HydratedCartRow, ProductBundle
from app.modules.cart.schemas import CartItemAddRequest
from app.modules.cart.service import CartService
from app.modules.catalogue.models import CategoryModel, PricingUnit, ProductModel
from app.modules.customers.models import CustomerProfileModel, SubstitutionPreference
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.calculator import PricableLineInput, calculate_basket_pricing
from app.modules.pricing_vat.models import (
    DeliveryVatMode,
    StoreSettingsModel,
    TaxCategoryModel,
    VatRoundingMode,
)
from app.modules.promotions.calculator import (
    calculate_promotion_discount,
    compute_promotion_lifecycle_status,
)
from app.modules.promotions.models import (
    DiscountType,
    PromotionLifecycleStatus,
    PromotionModel,
)
from app.modules.promotions.repository import AdminPromotionRedemptionRow
from app.modules.promotions.schemas import (
    PromotionCreateRequest,
    PromotionUpdateRequest,
    PromoValidateRequest,
)
from app.modules.promotions.service import PromotionService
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
        self.now = now
        self.promos_by_id: dict[UUID, PromotionModel] = {}
        self.redemptions: dict[tuple[UUID, UUID], int] = {}
        self.redemption_rows: list[AdminPromotionRedemptionRow] = []
        self.profiles_by_user: dict[UUID, CustomerProfileModel] = {}
        self.categories: dict[UUID, CategoryModel] = {}
        self.tax_categories: dict[UUID, TaxCategoryModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.carts: dict[UUID, CartModel] = {}
        self.cart_items: dict[tuple[UUID, UUID], CartItemModel] = {}
        self.store_settings: StoreSettingsModel | None = None
        self.audit_logs: list[AuditLogModel] = []


class _MemoryPromoRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_promotions(
        self,
        *,
        is_active: bool | None = None,
        code_query: str | None = None,
    ) -> list[PromotionModel]:
        rows = list(self._state.promos_by_id.values())
        if is_active is not None:
            rows = [p for p in rows if p.is_active is is_active]
        if code_query:
            needle = code_query.strip().upper()
            rows = [p for p in rows if needle in p.code.upper()]
        return sorted(rows, key=lambda p: (p.starts_at, p.code))

    async def get_promotion_by_id(
        self,
        promotion_id: UUID,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None:
        _ = for_update
        return self._state.promos_by_id.get(promotion_id)

    async def get_promotion_by_code(
        self,
        code: str,
        *,
        for_update: bool = False,
    ) -> PromotionModel | None:
        _ = for_update
        normalized = code.strip().upper()
        for promo in self._state.promos_by_id.values():
            if promo.code.upper() == normalized:
                return promo
        return None

    async def add_promotion(self, promotion: PromotionModel) -> PromotionModel:
        if promotion.id is None:
            promotion.id = uuid4()
        self._state.promos_by_id[promotion.id] = promotion
        return promotion

    async def count_customer_redemptions(
        self,
        promotion_id: UUID,
        customer_id: UUID,
    ) -> int:
        return self._state.redemptions.get((promotion_id, customer_id), 0)

    async def list_active_promotions(self, *, now: datetime) -> list[PromotionModel]:
        rows = [
            p
            for p in self._state.promos_by_id.values()
            if p.is_active
            and p.starts_at <= now < p.ends_at
            and (p.max_total_uses is None or p.current_uses < p.max_total_uses)
        ]
        return sorted(rows, key=lambda p: (p.ends_at, p.code))

    async def list_customer_redemption_counts(
        self,
        *,
        customer_id: UUID,
        promotion_ids: Sequence[UUID],
    ) -> dict[UUID, int]:
        return {
            pid: self._state.redemptions.get((pid, customer_id), 0)
            for pid in promotion_ids
            if self._state.redemptions.get((pid, customer_id), 0) > 0
        }

    async def get_promotion_redemption_summary(self, promotion_id: UUID) -> tuple[int, Decimal]:
        rows = [r for r in self._state.redemption_rows if r.promotion_id == promotion_id]
        total = quantize_eur(sum((r.discount_applied_eur for r in rows), ZERO_EUR))
        return len(rows), total

    async def list_promotion_redemptions(
        self,
        promotion_id: UUID,
        *,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[AdminPromotionRedemptionRow], int, Decimal]:
        rows = sorted(
            [r for r in self._state.redemption_rows if r.promotion_id == promotion_id],
            key=lambda r: r.created_at,
            reverse=True,
        )
        total_discount = quantize_eur(sum((r.discount_applied_eur for r in rows), ZERO_EUR))
        return rows[offset : offset + limit], len(rows), total_discount

    async def get_customer_profile_by_user_id(
        self,
        user_id: UUID,
    ) -> CustomerProfileModel | None:
        return self._state.profiles_by_user.get(user_id)

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _MemoryCartRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        return self._state.profiles_by_user.get(user_id)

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
        for item in self._state.cart_items.values():
            if item.cart_id != cart_id:
                continue
            product = self._state.products[item.product_id]
            category = self._state.categories[product.category_id]
            tax = self._state.tax_categories[product.tax_category_id]
            inv = self._state.inventory[product.id]
            rows.append((item, product, category, tax, inv))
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
        keys = [k for k, v in self._state.cart_items.items() if v.cart_id == cart_id]
        for key in keys:
            self._state.cart_items.pop(key, None)
        return len(keys)

    async def get_product_bundle(self, product_id: UUID) -> ProductBundle | None:
        product = self._state.products.get(product_id)
        if product is None:
            return None
        return (
            product,
            self._state.categories[product.category_id],
            self._state.tax_categories[product.tax_category_id],
            self._state.inventory[product.id],
        )

    async def get_product_bundles(self, product_ids: Sequence[UUID]) -> dict[UUID, ProductBundle]:
        out: dict[UUID, ProductBundle] = {}
        for pid in product_ids:
            bundle = await self.get_product_bundle(pid)
            if bundle is not None:
                out[pid] = bundle
        return out

    async def get_store_settings(self) -> StoreSettingsModel | None:
        return self._state.store_settings

    async def get_tax_category_by_code(
        self, code: str, *, active_only: bool = True
    ) -> TaxCategoryModel | None:
        return next(
            (
                t
                for t in self._state.tax_categories.values()
                if t.code == code and (not active_only or t.is_active)
            ),
            None,
        )


def _seed_catalogue(state: _MemoryState) -> tuple[UUID, UUID, UUID]:
    user_id = uuid4()
    customer_id = uuid4()
    state.profiles_by_user[user_id] = CustomerProfileModel(
        id=customer_id,
        user_id=user_id,
        first_name="Aoife",
        last_name="Murphy",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
    )
    cat_id = uuid4()
    state.categories[cat_id] = CategoryModel(
        id=cat_id,
        name="Beverages & Pantry",
        slug="beverages-pantry",
        sort_order=1,
        is_active=True,
    )
    std_tax_id = uuid4()
    zero_tax_id = uuid4()
    state.tax_categories[std_tax_id] = TaxCategoryModel(
        id=std_tax_id,
        code="STANDARD_23",
        name="Standard 23%",
        rate=Decimal("0.2300"),
        is_active=True,
    )
    state.tax_categories[zero_tax_id] = TaxCategoryModel(
        id=zero_tax_id,
        code="ZERO_0",
        name="Zero Rated Food",
        rate=Decimal("0.0000"),
        is_active=True,
    )
    state.store_settings = StoreSettingsModel(
        id=1,
        delivery_vat_mode=DeliveryVatMode.STANDARD_23.value,
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL.value,
        tax_config_confirmed=True,
    )

    cola_id = uuid4()
    state.products[cola_id] = ProductModel(
        id=cola_id,
        category_id=cat_id,
        tax_category_id=std_tax_id,
        sku="COLA-12PACK",
        name="Irish Craft Cola 12-Pack",
        slug="irish-craft-cola-12-pack",
        unit_price_incl_vat=Decimal("10.00"),
        deposit_amount_eur=Decimal("1.80"),
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="12 x 330ml",
        is_active=True,
    )
    state.inventory[cola_id] = InventoryItemModel(
        product_id=cola_id,
        on_hand_qty=Decimal("20.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("5.000"),
    )

    bread_id = uuid4()
    state.products[bread_id] = ProductModel(
        id=bread_id,
        category_id=cat_id,
        tax_category_id=zero_tax_id,
        sku="SODA-BREAD",
        name="Artisan Brown Soda Bread",
        slug="artisan-brown-soda-bread",
        unit_price_incl_vat=Decimal("10.00"),
        deposit_amount_eur=Decimal("0.00"),
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="800g loaf",
        is_active=True,
    )
    state.inventory[bread_id] = InventoryItemModel(
        product_id=bread_id,
        on_hand_qty=Decimal("20.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("5.000"),
    )
    return user_id, cola_id, bread_id


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lines", "discount_type", "discount_value", "max_cap", "expected_discount", "expected_allocs"),
    [
        (
            [Decimal("10.00"), Decimal("10.00"), Decimal("10.00")],
            DiscountType.FIXED_AMOUNT,
            Decimal("1.00"),
            None,
            Decimal("1.00"),
            [Decimal("0.34"), Decimal("0.33"), Decimal("0.33")],
        ),
        (
            [Decimal("1.00"), Decimal("2.00"), Decimal("3.00")],
            DiscountType.FIXED_AMOUNT,
            Decimal("1.00"),
            None,
            Decimal("1.00"),
            [Decimal("0.17"), Decimal("0.33"), Decimal("0.50")],
        ),
        (
            [Decimal("3.33"), Decimal("3.33"), Decimal("3.34")],
            DiscountType.PERCENTAGE,
            Decimal("10.00"),
            None,
            Decimal("1.00"),
            [Decimal("0.33"), Decimal("0.33"), Decimal("0.34")],
        ),
        (
            [Decimal("25.00"), Decimal("25.00")],
            DiscountType.PERCENTAGE,
            Decimal("20.00"),
            Decimal("7.50"),
            Decimal("7.50"),
            [Decimal("3.75"), Decimal("3.75")],
        ),
        (
            [Decimal("2.50"), Decimal("5.00")],
            DiscountType.FIXED_AMOUNT,
            Decimal("20.00"),
            None,
            Decimal("7.50"),
            [Decimal("2.50"), Decimal("5.00")],
        ),
    ],
)
def test_calculate_promotion_discount_exact_cent_largest_remainder(
    lines: list[Decimal],
    discount_type: DiscountType,
    discount_value: Decimal,
    max_cap: Decimal | None,
    expected_discount: Decimal,
    expected_allocs: list[Decimal],
) -> None:
    result = calculate_promotion_discount(
        discount_type=discount_type,
        discount_value=discount_value,
        line_merchandise_grosses=lines,
        max_discount_eur=max_cap,
    )

    assert result.discount_amount == expected_discount
    assert result.line_allocations == expected_allocs
    assert sum(result.line_allocations) == result.discount_amount
    assert result.discounted_subtotal_incl_vat == quantize_eur(sum(lines) - expected_discount)
    for alloc, line_gross in zip(result.line_allocations, lines, strict=True):
        assert Decimal("0.00") <= alloc <= line_gross


@pytest.mark.unit
def test_basket_pricing_excludes_drs_deposits_and_delivery_from_promo_discount() -> None:
    # Two merchandise lines (10.00 @ 23% VAT + 10.00 @ 0% VAT) with EUR 3.60 DRS + EUR 5.99 delivery
    promo_result = calculate_promotion_discount(
        discount_type=DiscountType.PERCENTAGE,
        discount_value=Decimal("50.00"),
        line_merchandise_grosses=[Decimal("10.00"), Decimal("10.00")],
    )
    assert promo_result.discount_amount == Decimal("10.00")
    assert promo_result.line_allocations == [Decimal("5.00"), Decimal("5.00")]

    # Even when FIXED_AMOUNT exceeds merchandise subtotal, DRS and delivery cannot be discounted
    capped_result = calculate_promotion_discount(
        discount_type=DiscountType.FIXED_AMOUNT,
        discount_value=Decimal("50.00"),
        line_merchandise_grosses=[Decimal("10.00"), Decimal("10.00")],
    )
    assert capped_result.discount_amount == Decimal("20.00")

    breakdown = calculate_basket_pricing(
        [
            PricableLineInput(
                product_id=uuid4(),
                ordered_qty=Decimal("2.000"),
                unit_price_incl_vat=Decimal("5.00"),
                deposit_amount_eur=Decimal("1.80"),
                tax_category_code="STANDARD_23",
                vat_rate=Decimal("0.2300"),
                pricing_unit=PricingUnit.UNIT,
            ),
            PricableLineInput(
                product_id=uuid4(),
                ordered_qty=Decimal("1.000"),
                unit_price_incl_vat=Decimal("10.00"),
                deposit_amount_eur=Decimal("0.00"),
                tax_category_code="ZERO_0",
                vat_rate=Decimal("0.0000"),
                pricing_unit=PricingUnit.UNIT,
            ),
        ],
        discount_amount=capped_result.discount_amount,
        delivery_fee_incl_vat=Decimal("5.99"),
        vat_rounding_mode=VatRoundingMode.LINE_LEVEL,
        delivery_vat_mode=DeliveryVatMode.STANDARD_23,
        standard_23_rate=Decimal("0.2300"),
    )

    assert breakdown.subtotal_incl_vat == Decimal("20.00")
    assert breakdown.discount_amount == Decimal("20.00")
    assert breakdown.deposit_total == Decimal("3.60")
    assert breakdown.delivery_fee_incl_vat == Decimal("5.99")
    # Merchandise reduced to 0.00; shopper still pays DRS 3.60 + delivery 5.99 = 9.59
    assert breakdown.total_amount == Decimal("9.59")


@pytest.mark.unit
def test_promotion_schemas_reject_float_and_invalid_bounds() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    with pytest.raises(ValidationError, match="float"):
        PromotionCreateRequest(
            code="SAVE10",
            discount_type=DiscountType.PERCENTAGE,
            discount_value=10.0,  # type: ignore[arg-type]
            starts_at=now,
            ends_at=now + timedelta(days=1),
        )

    with pytest.raises(ValidationError, match=r"100\.00"):
        PromotionCreateRequest(
            code="OVER100",
            discount_type=DiscountType.PERCENTAGE,
            discount_value=Decimal("101.00"),
            starts_at=now,
            ends_at=now + timedelta(days=1),
        )

    with pytest.raises(ValidationError, match="ends_at"):
        PromotionCreateRequest(
            code="BADWINDOW",
            discount_type=DiscountType.FIXED_AMOUNT,
            discount_value=Decimal("5.00"),
            starts_at=now,
            ends_at=now,
        )


@pytest.mark.unit
async def test_promotion_admin_crud_and_validation_rules() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, cola_id, bread_id = _seed_catalogue(state)
    service = PromotionService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        repo_factory=lambda _s: _MemoryPromoRepo(state),
        cart_repo_factory=lambda _s: _MemoryCartRepo(state),
        now_fn=lambda: state.now,
    )

    created = await service.create_promotion(
        PromotionCreateRequest(
            code=" winter10 ",
            discount_type=DiscountType.PERCENTAGE,
            discount_value=Decimal("10.00"),
            min_order_eur=Decimal("20.00"),
            max_discount_eur=Decimal("5.00"),
            max_total_uses=2,
            max_uses_per_customer=1,
            starts_at=now - timedelta(hours=1),
            ends_at=now + timedelta(days=7),
        ),
        actor_user_id=uuid4(),
        actor_role=UserRole.STORE_MANAGER,
        ip_address="192.0.2.10",
        request_id="req-create-promo",
    )
    assert created.code == "WINTER10"
    assert len(state.audit_logs) == 1
    assert state.audit_logs[0].action == "PROMOTION_CREATED"

    with pytest.raises(ConflictError, match="already exists"):
        await service.create_promotion(
            PromotionCreateRequest(
                code="winter10",
                discount_type=DiscountType.FIXED_AMOUNT,
                discount_value=Decimal("5.00"),
                starts_at=now,
                ends_at=now + timedelta(days=1),
            ),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

    # Cart-backed validation checks against persisted customer cart only
    cart_service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _s: _MemoryCartRepo(state),
        promo_repo_factory=lambda _s: _MemoryPromoRepo(state),
        clock=lambda: state.now,
    )

    # Empty basket rejected
    empty_check = await service.validate_promotion_for_user(
        user_id,
        PromoValidateRequest(code="WINTER10"),
    )
    assert empty_check.valid is False
    assert empty_check.reason_code == "PROMO_EMPTY_BASKET"
    assert empty_check.redemption_advisory is True

    # Minimum order check against persisted cart (1x Cola = 10.00 < 20.00)
    await cart_service.add_item(
        user_id, CartItemAddRequest(product_id=cola_id, quantity=Decimal("1"))
    )
    below_min = await service.validate_promotion_for_user(
        user_id,
        PromoValidateRequest(code="WINTER10"),
    )
    assert below_min.valid is False
    assert below_min.reason_code == "PROMO_MIN_ORDER_NOT_MET"
    assert below_min.merchandise_subtotal_incl_vat == Decimal("10.00")

    # Add 2nd Cola (20.00) + Bread (10.00) -> 30.00 subtotal (10% = 3.00 -> [2.00, 1.00])
    await cart_service.add_item(
        user_id, CartItemAddRequest(product_id=cola_id, quantity=Decimal("1"))
    )
    await cart_service.add_item(
        user_id, CartItemAddRequest(product_id=bread_id, quantity=Decimal("1"))
    )
    ok = await service.validate_promotion_for_user(
        user_id,
        PromoValidateRequest(code="winter10"),
    )
    assert ok.valid is True
    assert ok.redemption_advisory is True
    assert ok.discount_amount == Decimal("3.00")
    assert ok.line_allocations == [Decimal("2.00"), Decimal("1.00")]
    assert state.promos_by_id[created.id].current_uses == 0

    # Per-customer limit check
    customer_id = state.profiles_by_user[user_id].id
    state.redemptions[(created.id, customer_id)] = 1
    cust_limit = await service.validate_promotion_for_user(
        user_id,
        PromoValidateRequest(code="WINTER10"),
    )
    assert cust_limit.valid is False
    assert cust_limit.reason_code == "PROMO_CUSTOMER_LIMIT_REACHED"
    state.redemptions[(created.id, customer_id)] = 0

    # Global usage limit check
    state.promos_by_id[created.id].current_uses = 2
    global_limit = await service.validate_promotion_for_user(
        user_id,
        PromoValidateRequest(code="WINTER10"),
    )
    assert global_limit.valid is False
    assert global_limit.reason_code == "PROMO_USAGE_LIMIT_REACHED"
    state.promos_by_id[created.id].current_uses = 0

    # Update & audit log
    updated = await service.update_promotion(
        created.id,
        PromotionUpdateRequest(max_discount_eur=None, is_active=False),
        actor_user_id=uuid4(),
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id="req-upd-promo",
    )
    assert updated.max_discount_eur is None
    assert updated.is_active is False
    assert len(state.audit_logs) == 2
    assert state.audit_logs[1].action == "PROMOTION_UPDATED"

    with pytest.raises(NotFoundError, match="not found"):
        await service.update_promotion(
            uuid4(),
            PromotionUpdateRequest(is_active=True),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )


@pytest.mark.unit
async def test_cart_promo_apply_remove_and_drs_min_order_exclusion() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, cola_id, bread_id = _seed_catalogue(state)

    promo_id = uuid4()
    state.promos_by_id[promo_id] = PromotionModel(
        id=promo_id,
        code="FIFTEENOFF",
        discount_type=DiscountType.FIXED_AMOUNT.value,
        discount_value=Decimal("1.00"),
        min_order_eur=Decimal("15.00"),
        max_discount_eur=None,
        max_total_uses=None,
        max_uses_per_customer=1,
        current_uses=0,
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=5),
        is_active=True,
    )

    cart_service = CartService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        cart_repo_factory=lambda _s: _MemoryCartRepo(state),
        promo_repo_factory=lambda _s: _MemoryPromoRepo(state),
        clock=lambda: state.now,
    )

    # 1x Cola = EUR 10.00 merchandise + EUR 1.80 DRS = 11.80 total -> below 15.00 min_order_eur
    # Even 1x Cola (10.00) + 1x DRS? Adding 1 Cola: 10.00 < 15.00 -> rejected
    await cart_service.add_item(
        user_id, CartItemAddRequest(product_id=cola_id, quantity=Decimal("1"))
    )
    with pytest.raises(ValidationDomainError) as exc_info:
        await cart_service.apply_promo(user_id, "fifteenoff")
    assert exc_info.value.code == "PROMO_MIN_ORDER_NOT_MET"

    # Add Bread (10.00) -> 20.00 merchandise + 1.80 DRS; discount 1.00 -> [0.50, 0.50]
    await cart_service.add_item(
        user_id, CartItemAddRequest(product_id=bread_id, quantity=Decimal("1"))
    )
    applied = await cart_service.apply_promo(user_id, " fifteenoff ")
    assert applied.promo_code == "FIFTEENOFF"
    assert applied.discount_amount == Decimal("1.00")
    assert applied.subtotal_incl_vat == Decimal("20.00")
    assert applied.deposit_total == Decimal("1.80")
    assert applied.estimated_total_incl_vat == Decimal("20.80")
    assert [item.discount_allocated for item in applied.items] == [Decimal("0.50"), Decimal("0.50")]
    # Applying to cart is advisory and never consumes or increments current_uses pre-checkout
    assert state.promos_by_id[promo_id].current_uses == 0

    # Removing Bread drops merchandise below 15.00 -> cart stays 200 with promo_warning
    degraded = await cart_service.remove_item(user_id, bread_id)
    assert degraded.promo_code == "FIFTEENOFF"
    assert degraded.discount_amount == Decimal("0.00")
    assert degraded.promo_warning_code == "PROMO_MIN_ORDER_NOT_MET"
    assert degraded.has_warnings is True
    assert degraded.estimated_total_incl_vat == Decimal("11.80")

    # Remove promo clears promo_code cleanly
    removed = await cart_service.remove_promo(user_id)
    assert removed.promo_code is None
    assert removed.promo_warning is None
    assert removed.has_warnings is False

    # Confirm clear_cart resets promo_code as well
    await cart_service.add_item(
        user_id, CartItemAddRequest(product_id=bread_id, quantity=Decimal("1"))
    )
    await cart_service.apply_promo(user_id, "FIFTEENOFF")
    cleared = await cart_service.clear_cart(user_id)
    assert cleared.promo_code is None
    assert cleared.discount_amount == Decimal("0.00")


@pytest.mark.unit
async def test_promotion_lifecycle_statuses_limit_guard_active_offers_and_redemption_ledger() -> (
    None
):
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, _, _ = _seed_catalogue(state)
    customer_id = state.profiles_by_user[user_id].id
    service = PromotionService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        repo_factory=lambda _s: _MemoryPromoRepo(state),
        cart_repo_factory=lambda _s: _MemoryCartRepo(state),
        now_fn=lambda: state.now,
    )

    live = PromotionModel(
        id=uuid4(),
        code="LIVE10",
        discount_type=DiscountType.PERCENTAGE.value,
        discount_value=Decimal("10.00"),
        min_order_eur=Decimal("20.00"),
        max_discount_eur=Decimal("10.00"),
        max_total_uses=5,
        max_uses_per_customer=2,
        current_uses=3,
        starts_at=now - timedelta(hours=2),
        ends_at=now + timedelta(days=2),
        is_active=True,
    )
    scheduled = PromotionModel(
        id=uuid4(),
        code="SOON5",
        discount_type=DiscountType.FIXED_AMOUNT.value,
        discount_value=Decimal("5.00"),
        min_order_eur=Decimal("0.00"),
        max_discount_eur=None,
        max_total_uses=None,
        max_uses_per_customer=1,
        current_uses=0,
        starts_at=now + timedelta(hours=2),
        ends_at=now + timedelta(days=2),
        is_active=True,
    )
    expired = PromotionModel(
        id=uuid4(),
        code="OLD5",
        discount_type=DiscountType.FIXED_AMOUNT.value,
        discount_value=Decimal("5.00"),
        min_order_eur=Decimal("0.00"),
        max_discount_eur=None,
        max_total_uses=None,
        max_uses_per_customer=1,
        current_uses=0,
        starts_at=now - timedelta(days=5),
        ends_at=now - timedelta(hours=1),
        is_active=True,
    )
    exhausted = PromotionModel(
        id=uuid4(),
        code="FULL5",
        discount_type=DiscountType.FIXED_AMOUNT.value,
        discount_value=Decimal("5.00"),
        min_order_eur=Decimal("0.00"),
        max_discount_eur=None,
        max_total_uses=2,
        max_uses_per_customer=1,
        current_uses=2,
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=1),
        is_active=True,
    )
    paused = PromotionModel(
        id=uuid4(),
        code="PAUSED5",
        discount_type=DiscountType.FIXED_AMOUNT.value,
        discount_value=Decimal("5.00"),
        min_order_eur=Decimal("0.00"),
        max_discount_eur=None,
        max_total_uses=None,
        max_uses_per_customer=1,
        current_uses=0,
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=1),
        is_active=False,
    )
    for p in (live, scheduled, expired, exhausted, paused):
        state.promos_by_id[p.id] = p

    assert compute_promotion_lifecycle_status(live, now=now) == PromotionLifecycleStatus.LIVE
    assert (
        compute_promotion_lifecycle_status(scheduled, now=now) == PromotionLifecycleStatus.SCHEDULED
    )
    assert compute_promotion_lifecycle_status(expired, now=now) == PromotionLifecycleStatus.EXPIRED
    assert (
        compute_promotion_lifecycle_status(exhausted, now=now) == PromotionLifecycleStatus.EXHAUSTED
    )
    assert compute_promotion_lifecycle_status(paused, now=now) == PromotionLifecycleStatus.INACTIVE

    # List filter by lifecycle_status
    live_only = await service.list_promotions(lifecycle_status=PromotionLifecycleStatus.LIVE)
    assert [i.code for i in live_only.items] == ["LIVE10"]

    # Reject max_total_uses below current_uses (3), but allow exact cap (= 3)
    with pytest.raises(ValidationDomainError) as bad_limit:
        await service.update_promotion(
            live.id,
            PromotionUpdateRequest(max_total_uses=2),
            actor_user_id=uuid4(),
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id=None,
        )
    assert bad_limit.value.code == "INVALID_PROMOTION_LIMIT"

    capped = await service.update_promotion(
        live.id,
        PromotionUpdateRequest(max_total_uses=3),
        actor_user_id=uuid4(),
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )
    assert capped.lifecycle_status == PromotionLifecycleStatus.EXHAUSTED

    # Re-open limit to 5 and verify active customer discovery + redemption ledger
    await service.update_promotion(
        live.id,
        PromotionUpdateRequest(max_total_uses=5),
        actor_user_id=uuid4(),
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )
    state.redemptions[(live.id, customer_id)] = 1
    state.redemption_rows.append(
        AdminPromotionRedemptionRow(
            id=uuid4(),
            promotion_id=live.id,
            order_id=uuid4(),
            order_number="ORD-20261207-AAA111",
            order_status="CONFIRMED",
            customer_id=customer_id,
            customer_email="customer@example.ie",
            discount_applied_eur=Decimal("4.50"),
            created_at=now - timedelta(minutes=10),
        )
    )

    anon_active = await service.list_active_promotions_for_customer(user_id=None)
    assert [i.code for i in anon_active.items] == ["LIVE10"]
    assert anon_active.items[0].customer_redemptions_used is None
    assert anon_active.items[0].remaining_uses_for_customer is None

    cust_active = await service.list_active_promotions_for_customer(user_id=user_id)
    assert [i.code for i in cust_active.items] == ["LIVE10"]
    assert cust_active.items[0].customer_redemptions_used == 1
    assert cust_active.items[0].remaining_uses_for_customer == 1
    assert cust_active.items[0].eligible_for_customer is True

    detail = await service.get_admin_promotion_detail(live.id)
    assert detail.redemption_count == 1
    assert detail.total_discount_granted_eur == Decimal("4.50")

    ledger = await service.list_admin_promotion_redemptions(live.id, limit=10, offset=0)
    assert ledger.total == 1
    assert ledger.items[0].order_number == "ORD-20261207-AAA111"
    assert ledger.items[0].customer_email == "customer@example.ie"
