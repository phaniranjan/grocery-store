from collections.abc import Callable
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal
from typing import Any
from uuid import UUID

from app.core.exceptions import InsufficientStockError, NotFoundError, ValidationDomainError
from app.core.money import (
    ZERO_EUR,
    allocate_proportional_discount,
    calculate_line_drs_deposit,
    quantize_eur,
)
from app.core.uow import UnitOfWork
from app.modules.cart.models import CartItemModel, CartModel
from app.modules.cart.repository import (
    CartRepository,
    HydratedCartRow,
    ProductBundle,
    SqlAlchemyCartRepository,
)
from app.modules.cart.schemas import (
    CartItemAddRequest,
    CartItemResponse,
    CartItemUpdateRequest,
    CartItemWarningCode,
    CartItemWarningResponse,
    CartMergeNoticeCode,
    CartMergeNoticeResponse,
    CartMergeRequest,
    CartMergeResponse,
    CartResponse,
    CartVatBucketResponse,
)
from app.modules.catalogue.models import PricingUnit
from app.modules.catalogue.schemas import TaxCategorySummaryResponse
from app.modules.customers.models import CustomerProfileModel, SubstitutionPreference
from app.modules.inventory.models import InventoryItemModel
from app.modules.pricing_vat.calculator import (
    BasketPriceBreakdown,
    PricableLineInput,
    calculate_basket_pricing,
    validate_line_quantity,
)
from app.modules.pricing_vat.models import DeliveryVatMode, VatRoundingMode
from app.modules.promotions.calculator import evaluate_promotion_eligibility
from app.modules.promotions.repository import PromotionRepository, SqlAlchemyPromotionRepository

_ZERO_QTY = Decimal("0.000")
_QTY_SCALE = Decimal("0.001")
_MAX_CART_QTY = Decimal("9999999.999")
_RATE_SCALE = Decimal("0.0001")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _validate_raw_qty(quantity: Decimal) -> Decimal:
    """Validate positive Numeric(10, 3) bounds and scale without silently rounding."""
    if not quantity.is_finite() or quantity <= Decimal("0"):
        raise ValidationDomainError(
            "Ordered quantity must be greater than zero.",
            code="INVALID_QUANTITY",
        )
    if quantity > _MAX_CART_QTY or quantity != quantity.quantize(_QTY_SCALE):
        raise ValidationDomainError(
            "Ordered quantity exceeds Numeric(10, 3) precision or scale limits.",
            code="INVALID_QUANTITY",
        )
    return quantity


def _available_qty(inventory: InventoryItemModel) -> Decimal:
    return max(_ZERO_QTY, inventory.on_hand_qty - inventory.reserved_qty).quantize(_QTY_SCALE)


def _max_sellable_qty(available_qty: Decimal, pricing_unit: PricingUnit) -> Decimal:
    if pricing_unit == PricingUnit.UNIT:
        return available_qty.to_integral_value(rounding=ROUND_FLOOR).quantize(_QTY_SCALE)
    return available_qty


class CartService:
    """Domain service managing persistent customer carts, live pricing, and advisory stock checks.

    Stock availability and promotional eligibility checks at cart time are intentionally non-locking
    and advisory (carts never reserve inventory or consume promotion redemptions); authoritative
    stock reservation and promotion locking (`SELECT ... FOR UPDATE` on `promotions`) occur at
    checkout under global lock ordering.

    Adding, incrementing, or changing item quantity refreshes stored price/deposit/tax snapshots
    to current live values (acknowledging current pricing), whereas changing only
    `substitution_pref` preserves the prior snapshot and any price-change warnings.
    """

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        cart_repo_factory: Callable[[Any], CartRepository] = SqlAlchemyCartRepository,
        promo_repo_factory: Callable[[Any], PromotionRepository] = SqlAlchemyPromotionRepository,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._cart_repo_factory = cart_repo_factory
        self._promo_repo_factory = promo_repo_factory
        self._clock = clock

    async def _require_customer_profile(
        self,
        repo: CartRepository,
        user_id: UUID,
    ) -> CustomerProfileModel:
        profile = await repo.get_customer_profile_by_user_id(user_id)
        if profile is None or profile.anonymized_at is not None:
            raise NotFoundError(
                "Customer profile not found.",
                code="CUSTOMER_PROFILE_NOT_FOUND",
            )
        return profile

    @staticmethod
    def _validate_active_bundle(bundle: ProductBundle | None) -> ProductBundle:
        if bundle is None:
            raise NotFoundError("Product not found.", code="PRODUCT_NOT_FOUND")
        product, category, _tax_category, _inventory = bundle
        if not product.is_active or not category.is_active:
            raise ValidationDomainError(
                "This product is currently unavailable.",
                code="PRODUCT_INACTIVE",
            )
        return bundle

    async def _hydrate_cart_response(
        self,
        repo: CartRepository,
        *,
        session: Any = None,
        customer_id: UUID,
        cart: CartModel | None,
        rows: list[HydratedCartRow],
    ) -> CartResponse:
        store_settings = await repo.get_store_settings()
        tax_confirmed = bool(
            store_settings is not None
            and store_settings.tax_config_confirmed
            and store_settings.vat_rounding_mode is not None
            and store_settings.delivery_vat_mode is not None
        )

        line_grosses = [
            quantize_eur(
                quantize_eur(product.unit_price_incl_vat) * item.quantity.quantize(_QTY_SCALE)
            )
            for item, product, _category, _tax_category, _inv in rows
        ]

        discount_amount = ZERO_EUR
        line_discount_allocations = [ZERO_EUR for _ in rows]
        promo_warning_code: str | None = None
        promo_warning: str | None = None
        if cart is not None and cart.promo_code is not None:
            promo_repo = self._promo_repo_factory(session)
            promo = await promo_repo.get_promotion_by_code(cart.promo_code)
            redemptions = (
                await promo_repo.count_customer_redemptions(promo.id, customer_id)
                if promo is not None
                else 0
            )
            evaluation = evaluate_promotion_eligibility(
                promo=promo,
                requested_code=cart.promo_code,
                line_merchandise_grosses=line_grosses,
                customer_redemptions=redemptions,
                now=self._clock(),
            )
            if evaluation.eligible:
                discount_amount = evaluation.discount_amount
                line_discount_allocations = evaluation.line_allocations
            else:
                promo_warning_code = evaluation.reason_code
                promo_warning = evaluation.message

        basket_breakdown: BasketPriceBreakdown | None = None
        if tax_confirmed and rows:
            assert store_settings is not None
            assert store_settings.vat_rounding_mode is not None
            assert store_settings.delivery_vat_mode is not None

            delivery_vat_mode = DeliveryVatMode(store_settings.delivery_vat_mode)
            vat_rounding_mode = VatRoundingMode(store_settings.vat_rounding_mode)

            standard_23_rate: Decimal | None = None
            if delivery_vat_mode == DeliveryVatMode.STANDARD_23:
                std_cat = await repo.get_tax_category_by_code("STANDARD_23", active_only=True)
                if std_cat is not None:
                    standard_23_rate = std_cat.rate

            if delivery_vat_mode != DeliveryVatMode.STANDARD_23 or standard_23_rate is not None:
                pricable_lines = [
                    PricableLineInput(
                        product_id=item.product_id,
                        ordered_qty=item.quantity.quantize(_QTY_SCALE),
                        unit_price_incl_vat=quantize_eur(product.unit_price_incl_vat),
                        deposit_amount_eur=quantize_eur(product.deposit_amount_eur),
                        tax_category_code=tax_category.code,
                        vat_rate=tax_category.rate,
                        pricing_unit=PricingUnit(product.pricing_unit),
                    )
                    for item, product, _category, tax_category, _inv in rows
                ]
                try:
                    basket_breakdown = calculate_basket_pricing(
                        pricable_lines,
                        discount_amount=discount_amount,
                        delivery_fee_incl_vat=ZERO_EUR,
                        vat_rounding_mode=vat_rounding_mode,
                        delivery_vat_mode=delivery_vat_mode,
                        standard_23_rate=standard_23_rate,
                    )
                except ValidationDomainError:
                    basket_breakdown = None

        if basket_breakdown is None and discount_amount > ZERO_EUR and line_grosses:
            line_discount_allocations = allocate_proportional_discount(
                line_grosses,
                discount_amount,
            )

        items_out: list[CartItemResponse] = []
        subtotal_incl_vat = ZERO_EUR
        deposit_total = ZERO_EUR
        has_warnings = promo_warning is not None
        has_price_changes = False
        has_stock_issues = False

        for idx, (item, product, category, tax_category, inventory) in enumerate(rows):
            qty = item.quantity.quantize(_QTY_SCALE)
            live_price = quantize_eur(product.unit_price_incl_vat)
            live_deposit = quantize_eur(product.deposit_amount_eur)
            live_rate = tax_category.rate.quantize(_RATE_SCALE)

            snapshot_price = quantize_eur(item.unit_price_snapshot_eur)
            snapshot_deposit = quantize_eur(item.deposit_snapshot_eur)
            snapshot_rate = item.tax_rate_snapshot.quantize(_RATE_SCALE)

            price_changed = live_price != snapshot_price
            deposit_changed = live_deposit != snapshot_deposit
            tax_rate_changed = live_rate != snapshot_rate

            available_qty = _available_qty(inventory)
            in_stock = available_qty > _ZERO_QTY
            low_stock = available_qty <= inventory.low_stock_threshold
            item_active = bool(product.is_active and category.is_active)
            insufficient_stock = available_qty < qty

            warnings: list[CartItemWarningResponse] = []
            if not item_active:
                warnings.append(
                    CartItemWarningResponse(
                        code=CartItemWarningCode.PRODUCT_INACTIVE,
                        message=f"{product.name} is no longer available for purchase.",
                    )
                )
            if not in_stock:
                warnings.append(
                    CartItemWarningResponse(
                        code=CartItemWarningCode.OUT_OF_STOCK,
                        message=f"{product.name} is currently out of stock.",
                    )
                )
            elif insufficient_stock:
                warnings.append(
                    CartItemWarningResponse(
                        code=CartItemWarningCode.INSUFFICIENT_STOCK,
                        message=(
                            f"Only {available_qty} of {product.name} remain in stock "
                            f"(cart requests {qty})."
                        ),
                    )
                )
            if price_changed:
                warnings.append(
                    CartItemWarningResponse(
                        code=CartItemWarningCode.PRICE_CHANGED,
                        message=(
                            f"Unit price changed from EUR {snapshot_price} to EUR {live_price} "
                            "since addition."
                        ),
                    )
                )
            if deposit_changed:
                warnings.append(
                    CartItemWarningResponse(
                        code=CartItemWarningCode.DEPOSIT_CHANGED,
                        message=(
                            f"DRS deposit changed from EUR {snapshot_deposit} to "
                            f"EUR {live_deposit} since addition."
                        ),
                    )
                )
            if tax_rate_changed:
                warnings.append(
                    CartItemWarningResponse(
                        code=CartItemWarningCode.TAX_RATE_CHANGED,
                        message="Applicable VAT rate changed since addition.",
                    )
                )

            if warnings:
                has_warnings = True
            if price_changed or deposit_changed or tax_rate_changed:
                has_price_changes = True
            if not item_active or not in_stock or insufficient_stock:
                has_stock_issues = True

            if basket_breakdown is not None:
                priced_line = basket_breakdown.lines[idx]
                line_subtotal = priced_line.merchandise_gross_incl_vat
                line_discount = priced_line.discount_allocated
                line_deposit = priced_line.deposit_amount
                line_vat: Decimal | None = priced_line.vat_amount
                line_total = priced_line.line_total
            else:
                line_subtotal = line_grosses[idx]
                line_discount = line_discount_allocations[idx]
                try:
                    line_deposit = calculate_line_drs_deposit(live_deposit, qty)
                except ValueError:
                    line_deposit = quantize_eur(live_deposit * qty)
                line_vat = None
                line_total = quantize_eur(line_subtotal - line_discount) + line_deposit

            subtotal_incl_vat += line_subtotal
            deposit_total += line_deposit

            items_out.append(
                CartItemResponse(
                    id=item.id,
                    product_id=item.product_id,
                    sku=product.sku,
                    name=product.name,
                    slug=product.slug,
                    brand=product.brand,
                    image_url=product.image_url,
                    pricing_unit=PricingUnit(product.pricing_unit),
                    unit_display_label=product.unit_display_label,
                    quantity=qty,
                    substitution_pref=SubstitutionPreference(item.substitution_pref),
                    is_active=item_active,
                    available_qty=available_qty,
                    in_stock=in_stock,
                    low_stock=low_stock,
                    unit_price_incl_vat=live_price,
                    deposit_amount_eur=live_deposit,
                    tax_category=TaxCategorySummaryResponse.model_validate(tax_category),
                    unit_price_snapshot_eur=snapshot_price,
                    deposit_snapshot_eur=snapshot_deposit,
                    tax_rate_snapshot=snapshot_rate,
                    price_changed=price_changed,
                    deposit_changed=deposit_changed,
                    tax_rate_changed=tax_rate_changed,
                    unit_price_delta_eur=quantize_eur(live_price - snapshot_price),
                    insufficient_stock=insufficient_stock,
                    warnings=warnings,
                    line_subtotal_incl_vat=line_subtotal,
                    discount_allocated=line_discount,
                    line_deposit_total=line_deposit,
                    line_vat_amount=line_vat,
                    line_total_incl_vat=line_total,
                )
            )

        vat_buckets = (
            [
                CartVatBucketResponse(
                    vat_rate=bucket.vat_rate,
                    merchandise_gross_incl_vat=bucket.merchandise_gross_incl_vat,
                    merchandise_net_excl_vat=bucket.merchandise_net_excl_vat,
                    merchandise_vat_amount=bucket.merchandise_vat_amount,
                )
                for bucket in basket_breakdown.vat_buckets
            ]
            if basket_breakdown is not None
            else []
        )
        vat_total = basket_breakdown.vat_total if basket_breakdown is not None else None
        if tax_confirmed and not rows:
            vat_total = ZERO_EUR

        return CartResponse(
            id=cart.id if cart is not None else None,
            customer_id=customer_id,
            promo_code=cart.promo_code if cart is not None else None,
            items=items_out,
            item_count=len(items_out),
            has_warnings=has_warnings,
            has_price_changes=has_price_changes,
            has_stock_issues=has_stock_issues,
            subtotal_incl_vat=subtotal_incl_vat,
            discount_amount=discount_amount,
            promo_warning_code=promo_warning_code,
            promo_warning=promo_warning,
            deposit_total=deposit_total,
            vat_total=vat_total,
            vat_buckets=vat_buckets,
            estimated_total_incl_vat=(
                quantize_eur(subtotal_incl_vat - discount_amount) + deposit_total
            ),
            tax_config_confirmed=tax_confirmed,
            updated_at=cart.updated_at if cart is not None else None,
        )

    async def get_cart(self, user_id: UUID) -> CartResponse:
        """Return the customer's hydrated shopping cart without mutating snapshots."""
        async with self._uow_factory() as uow:
            repo = self._cart_repo_factory(uow.session)
            profile = await self._require_customer_profile(repo, user_id)
            cart = await repo.get_cart_by_customer_id(profile.id)
            rows = await repo.list_cart_items_hydrated(cart.id) if cart is not None else []
            return await self._hydrate_cart_response(
                repo,
                session=uow.session,
                customer_id=profile.id,
                cart=cart,
                rows=rows,
            )

    async def add_item(self, user_id: UUID, payload: CartItemAddRequest) -> CartResponse:
        """Add or increment a cart item after advisory stock validation and snapshot capture.

        Does not lock `inventory_items` or reserve stock; incrementing an existing item refreshes
        its price/deposit/tax snapshots to acknowledge the current live price.
        """
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._cart_repo_factory(uow.session)
            profile = await self._require_customer_profile(repo, user_id)
            product, _category, tax_category, inventory = self._validate_active_bundle(
                await repo.get_product_bundle(payload.product_id)
            )

            pricing_unit = PricingUnit(product.pricing_unit)
            live_deposit = quantize_eur(product.deposit_amount_eur)
            live_price = quantize_eur(product.unit_price_incl_vat)
            live_rate = tax_category.rate.quantize(_RATE_SCALE)

            validate_line_quantity(payload.quantity, pricing_unit, live_deposit)

            cart = await repo.get_or_create_cart_for_update(profile.id, updated_at=now)
            existing = await repo.get_cart_item(cart.id, payload.product_id, for_update=True)
            # Sum without prior quantization so out-of-bounds sums fail explicitly in validation.
            target_qty = (
                existing.quantity + payload.quantity if existing is not None else payload.quantity
            )
            validated_qty = validate_line_quantity(target_qty, pricing_unit, live_deposit)

            # Advisory check only: does not lock or reserve inventory across concurrent shoppers.
            available_qty = _available_qty(inventory)
            if available_qty <= _ZERO_QTY:
                raise InsufficientStockError(
                    f"{product.name} is currently out of stock.",
                    code="OUT_OF_STOCK",
                    details=[
                        {
                            "product_id": str(product.id),
                            "available_qty": str(available_qty),
                        }
                    ],
                )
            if validated_qty > available_qty:
                raise InsufficientStockError(
                    f"Only {available_qty} of {product.name} available in stock.",
                    code="INSUFFICIENT_STOCK",
                    details=[
                        {
                            "product_id": str(product.id),
                            "available_qty": str(available_qty),
                            "requested_qty": str(validated_qty),
                        }
                    ],
                )

            if existing is None:
                pref = (
                    payload.substitution_pref.value
                    if payload.substitution_pref is not None
                    else profile.default_substitution_pref
                )
                await repo.add_cart_item(
                    CartItemModel(
                        cart_id=cart.id,
                        product_id=product.id,
                        quantity=validated_qty,
                        substitution_pref=pref,
                        unit_price_snapshot_eur=live_price,
                        deposit_snapshot_eur=live_deposit,
                        tax_rate_snapshot=live_rate,
                        created_at=now,
                        updated_at=now,
                    )
                )
            else:
                existing.quantity = validated_qty
                if payload.substitution_pref is not None:
                    existing.substitution_pref = payload.substitution_pref.value
                existing.unit_price_snapshot_eur = live_price
                existing.deposit_snapshot_eur = live_deposit
                existing.tax_rate_snapshot = live_rate
                existing.updated_at = now

            cart.updated_at = now
            rows = await repo.list_cart_items_hydrated(cart.id)
            response = await self._hydrate_cart_response(
                repo,
                session=uow.session,
                customer_id=profile.id,
                cart=cart,
                rows=rows,
            )
            await uow.commit()
            return response

    async def update_item(
        self,
        user_id: UUID,
        product_id: UUID,
        payload: CartItemUpdateRequest,
    ) -> CartResponse:
        """Set explicit quantity and/or substitution preference on an existing cart line.

        Changing `quantity` refreshes snapshots to the latest live pricing (advisory stock check);
        changing only `substitution_pref` preserves existing snapshots and price-change warnings.
        """
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._cart_repo_factory(uow.session)
            profile = await self._require_customer_profile(repo, user_id)
            cart = await repo.get_cart_by_customer_id(profile.id, for_update=True)
            if cart is None:
                raise NotFoundError("Cart item not found.", code="CART_ITEM_NOT_FOUND")

            existing = await repo.get_cart_item(cart.id, product_id, for_update=True)
            if existing is None:
                raise NotFoundError("Cart item not found.", code="CART_ITEM_NOT_FOUND")

            if payload.quantity is not None:
                product, _category, tax_category, inventory = self._validate_active_bundle(
                    await repo.get_product_bundle(product_id)
                )
                pricing_unit = PricingUnit(product.pricing_unit)
                live_price = quantize_eur(product.unit_price_incl_vat)
                live_deposit = quantize_eur(product.deposit_amount_eur)
                live_rate = tax_category.rate.quantize(_RATE_SCALE)

                validated_qty = validate_line_quantity(payload.quantity, pricing_unit, live_deposit)
                available_qty = _available_qty(inventory)
                if available_qty <= _ZERO_QTY:
                    raise InsufficientStockError(
                        f"{product.name} is currently out of stock.",
                        code="OUT_OF_STOCK",
                        details=[
                            {
                                "product_id": str(product.id),
                                "available_qty": str(available_qty),
                            }
                        ],
                    )
                if validated_qty > available_qty:
                    raise InsufficientStockError(
                        f"Only {available_qty} of {product.name} available in stock.",
                        code="INSUFFICIENT_STOCK",
                        details=[
                            {
                                "product_id": str(product.id),
                                "available_qty": str(available_qty),
                                "requested_qty": str(validated_qty),
                            }
                        ],
                    )

                existing.quantity = validated_qty
                existing.unit_price_snapshot_eur = live_price
                existing.deposit_snapshot_eur = live_deposit
                existing.tax_rate_snapshot = live_rate

            if payload.substitution_pref is not None:
                existing.substitution_pref = payload.substitution_pref.value

            existing.updated_at = now
            cart.updated_at = now
            rows = await repo.list_cart_items_hydrated(cart.id)
            response = await self._hydrate_cart_response(
                repo,
                session=uow.session,
                customer_id=profile.id,
                cart=cart,
                rows=rows,
            )
            await uow.commit()
            return response

    async def remove_item(self, user_id: UUID, product_id: UUID) -> CartResponse:
        """Remove a product from the authenticated customer's cart."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._cart_repo_factory(uow.session)
            profile = await self._require_customer_profile(repo, user_id)
            cart = await repo.get_cart_by_customer_id(profile.id, for_update=True)
            if cart is None:
                raise NotFoundError("Cart item not found.", code="CART_ITEM_NOT_FOUND")

            existing = await repo.get_cart_item(cart.id, product_id, for_update=True)
            if existing is None:
                raise NotFoundError("Cart item not found.", code="CART_ITEM_NOT_FOUND")

            await repo.delete_cart_item(existing)
            cart.updated_at = now
            rows = await repo.list_cart_items_hydrated(cart.id)
            response = await self._hydrate_cart_response(
                repo,
                session=uow.session,
                customer_id=profile.id,
                cart=cart,
                rows=rows,
            )
            await uow.commit()
            return response

    async def clear_cart(self, user_id: UUID) -> CartResponse:
        """Remove all items from the authenticated customer's cart."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._cart_repo_factory(uow.session)
            profile = await self._require_customer_profile(repo, user_id)
            cart = await repo.get_cart_by_customer_id(profile.id, for_update=True)
            if cart is not None:
                await repo.clear_cart_items(cart.id)
                cart.promo_code = None
                cart.updated_at = now
            response = await self._hydrate_cart_response(
                repo,
                session=uow.session,
                customer_id=profile.id,
                cart=cart,
                rows=[],
            )
            if cart is not None:
                await uow.commit()
            return response

    async def merge_guest_items(
        self,
        user_id: UUID,
        payload: CartMergeRequest,
    ) -> CartMergeResponse:
        """Merge local guest cart items into the persisted cart, capping or skipping gracefully."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._cart_repo_factory(uow.session)
            profile = await self._require_customer_profile(repo, user_id)
            cart = await repo.get_or_create_cart_for_update(profile.id, updated_at=now)
            existing_rows = await repo.list_cart_items_hydrated(cart.id, for_update=True)
            existing_by_product = {item.product_id: item for item, *_rest in existing_rows}

            bundles = await repo.get_product_bundles([entry.product_id for entry in payload.items])

            # Group and validate raw quantities without pre-quantizing so invalid scale or
            # Numeric(10, 3) overflow is always rejected instead of silently rounded.
            aggregated_qty: dict[UUID, Decimal] = {}
            aggregated_pref: dict[UUID, SubstitutionPreference | None] = {}
            for entry in payload.items:
                _validate_raw_qty(entry.quantity)
                bundle = bundles.get(entry.product_id)
                if bundle is not None:
                    product, category, _tax_category, _inv = bundle
                    if product.is_active and category.is_active:
                        validate_line_quantity(
                            entry.quantity,
                            PricingUnit(product.pricing_unit),
                            quantize_eur(product.deposit_amount_eur),
                        )

                raw_aggregate = aggregated_qty.get(entry.product_id, Decimal("0")) + entry.quantity
                _validate_raw_qty(raw_aggregate)
                if bundle is not None:
                    product, category, _tax_category, _inv = bundle
                    if product.is_active and category.is_active:
                        validate_line_quantity(
                            raw_aggregate,
                            PricingUnit(product.pricing_unit),
                            quantize_eur(product.deposit_amount_eur),
                        )
                aggregated_qty[entry.product_id] = raw_aggregate.quantize(_QTY_SCALE)
                if entry.substitution_pref is not None:
                    aggregated_pref[entry.product_id] = entry.substitution_pref
                elif entry.product_id not in aggregated_pref:
                    aggregated_pref[entry.product_id] = None

            notices: list[CartMergeNoticeResponse] = []
            mutated = False

            for product_id, guest_qty in aggregated_qty.items():
                bundle = bundles.get(product_id)
                if bundle is None:
                    notices.append(
                        CartMergeNoticeResponse(
                            product_id=product_id,
                            code=CartMergeNoticeCode.PRODUCT_UNAVAILABLE_SKIPPED,
                            message="Product no longer exists and was skipped during cart merge.",
                            requested_quantity=guest_qty,
                            applied_quantity=_ZERO_QTY,
                        )
                    )
                    continue

                product, category, tax_category, inventory = bundle
                if not product.is_active or not category.is_active:
                    notices.append(
                        CartMergeNoticeResponse(
                            product_id=product_id,
                            code=CartMergeNoticeCode.PRODUCT_UNAVAILABLE_SKIPPED,
                            message=(
                                f"{product.name} is inactive and was skipped during cart merge."
                            ),
                            requested_quantity=guest_qty,
                            applied_quantity=_ZERO_QTY,
                        )
                    )
                    continue

                pricing_unit = PricingUnit(product.pricing_unit)
                live_price = quantize_eur(product.unit_price_incl_vat)
                live_deposit = quantize_eur(product.deposit_amount_eur)
                live_rate = tax_category.rate.quantize(_RATE_SCALE)
                available_qty = _available_qty(inventory)
                max_sellable = _max_sellable_qty(available_qty, pricing_unit)

                existing_item = existing_by_product.get(product_id)
                existing_qty = existing_item.quantity if existing_item is not None else Decimal("0")
                desired_total = validate_line_quantity(
                    existing_qty + guest_qty,
                    pricing_unit,
                    live_deposit,
                )
                requested_pref = aggregated_pref.get(product_id)

                if existing_item is None:
                    if max_sellable <= _ZERO_QTY:
                        notices.append(
                            CartMergeNoticeResponse(
                                product_id=product_id,
                                code=CartMergeNoticeCode.OUT_OF_STOCK_SKIPPED,
                                message=f"{product.name} is out of stock and was skipped.",
                                requested_quantity=guest_qty,
                                applied_quantity=_ZERO_QTY,
                            )
                        )
                        continue

                    if desired_total > max_sellable:
                        applied_qty = max_sellable
                        notice_code = CartMergeNoticeCode.CAPPED_TO_STOCK
                        notice_msg = (
                            f"{product.name} was capped at available stock ({max_sellable})."
                        )
                    else:
                        applied_qty = desired_total
                        notice_code = CartMergeNoticeCode.MERGED
                        notice_msg = f"Added {applied_qty} of {product.name} to your cart."

                    pref = (
                        requested_pref.value
                        if requested_pref is not None
                        else profile.default_substitution_pref
                    )
                    await repo.add_cart_item(
                        CartItemModel(
                            cart_id=cart.id,
                            product_id=product_id,
                            quantity=applied_qty,
                            substitution_pref=pref,
                            unit_price_snapshot_eur=live_price,
                            deposit_snapshot_eur=live_deposit,
                            tax_rate_snapshot=live_rate,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    mutated = True
                    notices.append(
                        CartMergeNoticeResponse(
                            product_id=product_id,
                            code=notice_code,
                            message=notice_msg,
                            requested_quantity=guest_qty,
                            applied_quantity=applied_qty,
                        )
                    )
                else:
                    if max_sellable <= _ZERO_QTY:
                        notices.append(
                            CartMergeNoticeResponse(
                                product_id=product_id,
                                code=CartMergeNoticeCode.OUT_OF_STOCK_SKIPPED,
                                message=(
                                    f"{product.name} is out of stock; existing cart quantity "
                                    "was preserved."
                                ),
                                requested_quantity=guest_qty,
                                applied_quantity=_ZERO_QTY,
                            )
                        )
                        continue

                    if existing_qty >= max_sellable:
                        notices.append(
                            CartMergeNoticeResponse(
                                product_id=product_id,
                                code=CartMergeNoticeCode.CAPPED_TO_STOCK,
                                message=(
                                    f"{product.name} is already at maximum available stock "
                                    f"({existing_qty})."
                                ),
                                requested_quantity=guest_qty,
                                applied_quantity=_ZERO_QTY,
                            )
                        )
                        continue

                    if desired_total > max_sellable:
                        new_total = max_sellable
                        added_qty = (new_total - existing_qty).quantize(_QTY_SCALE)
                        notice_code = CartMergeNoticeCode.CAPPED_TO_STOCK
                        notice_msg = (
                            f"{product.name} was capped at available stock ({max_sellable})."
                        )
                    else:
                        new_total = desired_total
                        added_qty = guest_qty
                        notice_code = CartMergeNoticeCode.MERGED
                        notice_msg = f"Merged {added_qty} of {product.name} into your cart."

                    existing_item.quantity = new_total
                    if requested_pref is not None:
                        existing_item.substitution_pref = requested_pref.value
                    existing_item.unit_price_snapshot_eur = live_price
                    existing_item.deposit_snapshot_eur = live_deposit
                    existing_item.tax_rate_snapshot = live_rate
                    existing_item.updated_at = now
                    mutated = True
                    notices.append(
                        CartMergeNoticeResponse(
                            product_id=product_id,
                            code=notice_code,
                            message=notice_msg,
                            requested_quantity=guest_qty,
                            applied_quantity=added_qty,
                        )
                    )

            if mutated:
                cart.updated_at = now

            rows = await repo.list_cart_items_hydrated(cart.id)
            cart_response = await self._hydrate_cart_response(
                repo,
                session=uow.session,
                customer_id=profile.id,
                cart=cart,
                rows=rows,
            )
            await uow.commit()
            return CartMergeResponse(cart=cart_response, notices=notices)

    async def apply_promo(self, user_id: UUID, code: str) -> CartResponse:
        """Validate and attach a promotional discount code to the customer's cart.

        Promotion eligibility and usage-limit checks at cart time are advisory only and do not
        reserve a redemption or increment `promotions.current_uses`. Checkout must lock the
        `promotions` row with `SELECT ... FOR UPDATE`, revalidate global and per-customer limits,
        and consume/record the redemption atomically within the order-creation transaction.
        """
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._cart_repo_factory(uow.session)
            profile = await self._require_customer_profile(repo, user_id)
            cart = await repo.get_cart_by_customer_id(profile.id, for_update=True)
            if cart is None:
                raise ValidationDomainError(
                    "Add eligible items to your cart before applying a promotion code.",
                    code="PROMO_EMPTY_BASKET",
                )

            rows = await repo.list_cart_items_hydrated(cart.id)
            line_grosses = [
                quantize_eur(
                    quantize_eur(product.unit_price_incl_vat) * item.quantity.quantize(_QTY_SCALE)
                )
                for item, product, _cat, _tax, _inv in rows
            ]

            promo_repo = self._promo_repo_factory(uow.session)
            promo = await promo_repo.get_promotion_by_code(code)
            if promo is None:
                raise NotFoundError("Promotion code was not found.", code="PROMO_NOT_FOUND")

            redemptions = await promo_repo.count_customer_redemptions(promo.id, profile.id)
            evaluation = evaluate_promotion_eligibility(
                promo=promo,
                requested_code=code,
                line_merchandise_grosses=line_grosses,
                customer_redemptions=redemptions,
                now=now,
            )
            if not evaluation.eligible:
                raise ValidationDomainError(
                    evaluation.message or "Promotion code is not eligible for this cart.",
                    code=evaluation.reason_code or "PROMO_INELIGIBLE",
                )

            cart.promo_code = promo.code
            cart.updated_at = now
            response = await self._hydrate_cart_response(
                repo,
                session=uow.session,
                customer_id=profile.id,
                cart=cart,
                rows=rows,
            )
            await uow.commit()
            return response

    async def remove_promo(self, user_id: UUID) -> CartResponse:
        """Remove any promotional discount code currently attached to the customer's cart."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._cart_repo_factory(uow.session)
            profile = await self._require_customer_profile(repo, user_id)
            cart = await repo.get_cart_by_customer_id(profile.id, for_update=True)
            if cart is None:
                return await self._hydrate_cart_response(
                    repo,
                    session=uow.session,
                    customer_id=profile.id,
                    cart=None,
                    rows=[],
                )

            if cart.promo_code is not None:
                cart.promo_code = None
                cart.updated_at = now
            rows = await repo.list_cart_items_hydrated(cart.id)
            response = await self._hydrate_cart_response(
                repo,
                session=uow.session,
                customer_id=profile.id,
                cart=cart,
                rows=rows,
            )
            await uow.commit()
            return response
