import hashlib
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ExternalServiceUnavailableError,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    InsufficientStockError,
    NotFoundError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.core.money import ZERO_EUR, calculate_line_drs_deposit, quantize_eur, to_stripe_cents
from app.core.uow import UnitOfWork
from app.modules.cart.repository import HydratedCartRow
from app.modules.catalogue.models import PricingUnit
from app.modules.checkout.gateway import PaymentInitiationGateway
from app.modules.checkout.models import (
    CHECKOUT_CONFIRM_ENDPOINT as CHECKOUT_CONFIRM_ENDPOINT,
)
from app.modules.checkout.models import (
    IdempotencyKeyModel,
    IdempotencyStatus,
)
from app.modules.checkout.repository import CheckoutRepository, SqlAlchemyCheckoutRepository
from app.modules.checkout.schemas import (
    CheckoutConfirmRequest,
    CheckoutConfirmResponse,
    CheckoutLinePreviewResponse,
    CheckoutPreviewRequest,
    CheckoutPreviewResponse,
    CheckoutVatBucketResponse,
)
from app.modules.customers.models import (
    CustomerAddressModel,
    CustomerProfileModel,
    SubstitutionPreference,
)
from app.modules.orders.models import (
    CollectionFulfilmentModel,
    CollectionFulfilmentStatus,
    DeliveryFulfilmentModel,
    DeliveryFulfilmentStatus,
    OrderItemModel,
    OrderModel,
    OrderStatus,
    OrderStatusHistoryModel,
    PickStatus,
    StockReservationModel,
    StockReservationStatus,
)
from app.modules.payments.models import PaymentModel, PaymentStatus
from app.modules.payments.transitions import (
    build_confirm_response_for_order,
    release_pending_order_holds,
)
from app.modules.pricing_vat.calculator import (
    BasketPriceBreakdown,
    PricableLineInput,
    calculate_basket_pricing,
    ensure_tax_configuration_confirmed,
    validate_line_quantity,
)
from app.modules.pricing_vat.models import DeliveryVatMode, StoreSettingsModel, VatRoundingMode
from app.modules.promotions.calculator import evaluate_promotion_eligibility
from app.modules.promotions.models import PromotionRedemptionModel
from app.modules.slots.calculator import assert_slot_bookable, evaluate_serviceability_and_fees
from app.modules.slots.models import FulfilmentType

_QTY_SCALE = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")
_RESERVATION_TTL = timedelta(minutes=15)
_IDEMPOTENCY_TTL = timedelta(hours=24)
_PICKUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _compute_request_hash(payload: CheckoutConfirmRequest) -> str:
    canonical = json.dumps(
        {
            "address_id": str(payload.address_id) if payload.address_id is not None else None,
            "customer_notes": payload.customer_notes,
            "fulfilment_type": payload.fulfilment_type.value,
            "loyalty_points_to_redeem": payload.loyalty_points_to_redeem,
            "promo_code": payload.promo_code,
            "slot_id": str(payload.slot_id),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _generate_order_number(now: datetime) -> str:
    return f"ORD-{now.strftime('%Y%m%d')}-{secrets.token_hex(4).upper()}"


async def _generate_unique_pickup_code(repo: CheckoutRepository) -> str:
    for _ in range(16):
        candidate = "".join(secrets.choice(_PICKUP_ALPHABET) for _ in range(6))
        if not await repo.is_active_pickup_code(candidate):
            return candidate
    raise ExternalServiceUnavailableError(
        "Unable to allocate a unique collection pickup code.",
        code="PICKUP_CODE_EXHAUSTED",
    )


@dataclass(frozen=True)
class _PreparedCheckout:
    profile: CustomerProfileModel
    settings: StoreSettingsModel
    cart_id: UUID
    rows: list[HydratedCartRow]
    address: CustomerAddressModel | None
    normalized_eircode: str | None
    promo_id: UUID | None
    promo_code: str | None
    promo_discount_amount: Decimal
    loyalty_points_to_redeem: int
    loyalty_discount_amount: Decimal
    loyalty_available_points: int
    loyalty_max_redeemable_points: int
    estimated_points_earned: int
    loyalty_program_enabled: bool
    min_order_eur: Decimal
    free_delivery_applied: bool
    breakdown: BasketPriceBreakdown


@dataclass(frozen=True)
class _PendingOrderContext:
    order: OrderModel
    address_id: UUID | None
    normalized_eircode: str | None
    pickup_code: str | None
    promo_code: str | None
    reservation_expires_at: datetime


class CheckoutService:
    """Two-phase transactional checkout orchestrator enforcing global lock ordering.

    Global lock order in `Tx1`:
      `idempotency_keys` -> `carts` -> `fulfilment_slots FOR UPDATE` ->
      `inventory_items FOR UPDATE ORDER BY product_id ASC` ->
      `promotions FOR UPDATE` (if used) -> insert `orders` (`PENDING_PAYMENT`) ->
      insert `stock_reservations ORDER BY product_id ASC` (and `promotion_redemptions`).

    Acquiring `FOR UPDATE` on `fulfilment_slots` and `promotions` before `INSERT INTO orders`
    prevents PostgreSQL FK `FOR KEY SHARE -> FOR UPDATE` lock-upgrade deadlocks under concurrency.

    Phase B initiates the payment intent outside any database transaction/lock. Uncertain payment
    failures (`ExternalServiceUnavailableError`) return `503 PAYMENT_STATUS_UNCERTAIN` while
    strictly preserving `Tx1` stock and slot holds. Stripe compensation and webhook recovery remain
    isolated for Task 1.11.
    """

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        payment_gateway: PaymentInitiationGateway,
        repo_factory: Callable[[AsyncSession], CheckoutRepository] = SqlAlchemyCheckoutRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._payment_gateway = payment_gateway
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    @staticmethod
    def _normalize_idempotency_key(raw_key: str | None) -> str:
        if raw_key is None or not raw_key.strip():
            raise ValidationDomainError(
                "Idempotency-Key header is required.",
                code="MISSING_IDEMPOTENCY_KEY",
            )
        cleaned = raw_key.strip()
        if len(cleaned) > 128:
            raise ValidationDomainError(
                "Idempotency-Key header cannot exceed 128 characters.",
                code="INVALID_IDEMPOTENCY_KEY",
            )
        return cleaned

    async def _prepare_checkout(
        self,
        repo: CheckoutRepository,
        *,
        user_id: UUID,
        payload: CheckoutPreviewRequest | CheckoutConfirmRequest,
        now: datetime,
        lock_cart: bool,
    ) -> _PreparedCheckout:
        profile = await repo.get_customer_profile_by_user_id(user_id)
        if profile is None or profile.anonymized_at is not None:
            raise NotFoundError("Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND")

        settings = await repo.get_store_settings()
        ensure_tax_configuration_confirmed(settings)
        assert settings is not None
        assert settings.delivery_vat_mode is not None
        assert settings.vat_rounding_mode is not None

        delivery_vat_mode = DeliveryVatMode(settings.delivery_vat_mode)
        vat_rounding_mode = VatRoundingMode(settings.vat_rounding_mode)

        standard_23_rate: Decimal | None = None
        if delivery_vat_mode == DeliveryVatMode.STANDARD_23:
            std_cat = await repo.get_tax_category_by_code("STANDARD_23", active_only=True)
            if std_cat is None:
                raise ValidationDomainError(
                    "Active STANDARD_23 tax category is required for delivery VAT.",
                    code="TAX_CONFIGURATION_UNCONFIRMED",
                )
            standard_23_rate = std_cat.rate

        cart = await repo.get_cart_by_customer_id(profile.id, for_update=lock_cart)
        if cart is None:
            raise ValidationDomainError("Your shopping cart is empty.", code="CART_EMPTY")

        rows = await repo.list_cart_items_hydrated(cart.id)
        if not rows:
            raise ValidationDomainError("Your shopping cart is empty.", code="CART_EMPTY")

        pricable_lines: list[PricableLineInput] = []
        line_grosses: list[Decimal] = []
        for item, product, category, tax_category, _inv in rows:
            if not product.is_active or not category.is_active:
                raise ValidationDomainError(
                    f"Product '{product.name}' is no longer available.",
                    code="PRODUCT_INACTIVE",
                    details=[{"product_id": str(product.id)}],
                )
            qty = item.quantity.quantize(_QTY_SCALE)
            unit_price = quantize_eur(product.unit_price_incl_vat)
            deposit_eur = quantize_eur(product.deposit_amount_eur)
            pricing_unit = PricingUnit(product.pricing_unit)
            validate_line_quantity(qty, pricing_unit, deposit_eur)

            line_grosses.append(quantize_eur(unit_price * qty))
            pricable_lines.append(
                PricableLineInput(
                    product_id=product.id,
                    ordered_qty=qty,
                    unit_price_incl_vat=unit_price,
                    deposit_amount_eur=deposit_eur,
                    tax_category_code=tax_category.code,
                    vat_rate=tax_category.rate,
                    pricing_unit=pricing_unit,
                )
            )

        merchandise_subtotal = quantize_eur(sum(line_grosses, ZERO_EUR))

        address: CustomerAddressModel | None = None
        eircode_input: str | None = None
        if payload.fulfilment_type == FulfilmentType.DELIVERY:
            assert payload.address_id is not None
            address = await repo.get_customer_address(profile.id, payload.address_id)
            if address is None:
                raise NotFoundError("Delivery address not found.", code="ADDRESS_NOT_FOUND")
            eircode_input = address.eircode

        quote = evaluate_serviceability_and_fees(
            slot_type=payload.fulfilment_type,
            settings=settings,
            eircode=eircode_input,
            merchandise_subtotal_incl_vat=merchandise_subtotal,
        )
        if not quote.serviceable:
            raise ValidationDomainError(
                quote.message or "Selected address is outside the delivery coverage area.",
                code=quote.reason_code or "EIRCODE_OUT_OF_AREA",
            )
        if not quote.meets_min_order:
            raise ValidationDomainError(
                (
                    f"Minimum merchandise order of EUR {quote.min_order_eur:.2f} "
                    "(excluding DRS deposits and delivery fees) is required."
                ),
                code="MIN_ORDER_NOT_MET",
            )

        requested_promo = payload.promo_code if payload.promo_code is not None else cart.promo_code
        discount_amount = ZERO_EUR
        resolved_promo_id: UUID | None = None
        resolved_promo_code: str | None = None
        if requested_promo is not None:
            promo = await repo.get_promotion_by_code(requested_promo, for_update=False)
            if promo is None:
                raise NotFoundError("Promotion code was not found.", code="PROMO_NOT_FOUND")
            redemptions = await repo.count_customer_redemptions(promo.id, profile.id)
            eval_result = evaluate_promotion_eligibility(
                promo=promo,
                requested_code=requested_promo,
                line_merchandise_grosses=line_grosses,
                customer_redemptions=redemptions,
                now=now,
            )
            if not eval_result.eligible:
                raise ValidationDomainError(
                    eval_result.message or "Promotion code is not eligible for this order.",
                    code=eval_result.reason_code or "PROMO_INELIGIBLE",
                )
            discount_amount = eval_result.discount_amount
            resolved_promo_id = promo.id
            resolved_promo_code = eval_result.code

        merchandise_after_promo = max(
            ZERO_EUR, quantize_eur(merchandise_subtotal - discount_amount)
        )
        pre_deposits_total = quantize_eur(
            sum(
                (
                    calculate_line_drs_deposit(line.deposit_amount_eur, line.ordered_qty)
                    for line in pricable_lines
                ),
                start=ZERO_EUR,
            )
        )
        delivery_and_drs_eur = quantize_eur(pre_deposits_total + quote.fee_incl_vat)

        loyalty_points_to_redeem = 0
        loyalty_discount_amount = ZERO_EUR
        loyalty_available_points = 0
        loyalty_max_redeemable_points = 0
        estimated_points_earned = 0
        loyalty_program_enabled = False

        session = getattr(repo, "_session", None)
        if isinstance(session, AsyncSession):
            from app.modules.loyalty.calculator import (
                calculate_earned_points,
                calculate_loyalty_redemption_quote,
            )
            from app.modules.loyalty.repository import SqlAlchemyLoyaltyRepository

            loyalty_repo = SqlAlchemyLoyaltyRepository(session)
            loyalty_config = await loyalty_repo.ensure_config(now=now)
            loyalty_account = await loyalty_repo.get_account_by_customer_id(profile.id)
            loyalty_available_points = (
                max(0, loyalty_account.points_balance) if loyalty_account is not None else 0
            )
            loyalty_program_enabled = loyalty_config.is_enabled
            redemption_quote = calculate_loyalty_redemption_quote(
                config=loyalty_config,
                account_balance=(
                    loyalty_account.points_balance if loyalty_account is not None else 0
                ),
                requested_points=payload.loyalty_points_to_redeem,
                merchandise_after_promo_eur=merchandise_after_promo,
                delivery_and_drs_eur=delivery_and_drs_eur,
            )
            loyalty_points_to_redeem = redemption_quote.points_to_redeem
            loyalty_discount_amount = redemption_quote.loyalty_discount_eur
            loyalty_max_redeemable_points = redemption_quote.max_redeemable_points_for_order
            if loyalty_config.is_enabled:
                qualifying_after_all_discounts = max(
                    ZERO_EUR,
                    quantize_eur(merchandise_after_promo - loyalty_discount_amount),
                )
                estimated_points_earned = calculate_earned_points(
                    qualifying_after_all_discounts,
                    loyalty_config.earn_points_per_eur,
                )
        elif payload.loyalty_points_to_redeem > 0:
            raise ValidationDomainError(
                "Requested loyalty points exceed your available balance.",
                code="INSUFFICIENT_LOYALTY_POINTS",
            )

        combined_discount = quantize_eur(discount_amount + loyalty_discount_amount)
        breakdown = calculate_basket_pricing(
            pricable_lines,
            discount_amount=combined_discount,
            delivery_fee_incl_vat=quote.fee_incl_vat,
            vat_rounding_mode=vat_rounding_mode,
            delivery_vat_mode=delivery_vat_mode,
            standard_23_rate=standard_23_rate,
        )

        return _PreparedCheckout(
            profile=profile,
            settings=settings,
            cart_id=cart.id,
            rows=rows,
            address=address,
            normalized_eircode=quote.normalized_eircode,
            promo_id=resolved_promo_id,
            promo_code=resolved_promo_code,
            promo_discount_amount=discount_amount,
            loyalty_points_to_redeem=loyalty_points_to_redeem,
            loyalty_discount_amount=loyalty_discount_amount,
            loyalty_available_points=loyalty_available_points,
            loyalty_max_redeemable_points=loyalty_max_redeemable_points,
            estimated_points_earned=estimated_points_earned,
            loyalty_program_enabled=loyalty_program_enabled,
            min_order_eur=quote.min_order_eur,
            free_delivery_applied=quote.free_delivery_applied,
            breakdown=breakdown,
        )

    async def preview_checkout(
        self,
        user_id: UUID,
        payload: CheckoutPreviewRequest,
    ) -> CheckoutPreviewResponse:
        """Validate checkout preconditions and return an authoritative pricing preview."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            prepared = await self._prepare_checkout(
                repo,
                user_id=user_id,
                payload=payload,
                now=now,
                lock_cart=False,
            )

            slot = await repo.get_slot_by_id(payload.slot_id, for_update=False)
            if slot is None:
                raise NotFoundError("Fulfilment slot not found.", code="SLOT_NOT_FOUND")
            assert_slot_bookable(slot, now=now, expected_slot_type=payload.fulfilment_type)

            shortages: list[dict[str, Any]] = []
            for item, product, _cat, _tax, inv in prepared.rows:
                available = max(_ZERO_QTY, inv.on_hand_qty - inv.reserved_qty).quantize(_QTY_SCALE)
                requested = item.quantity.quantize(_QTY_SCALE)
                if available < requested:
                    shortages.append(
                        {
                            "product_id": str(product.id),
                            "sku": product.sku,
                            "requested_qty": str(requested),
                            "available_qty": str(available),
                        }
                    )
            if shortages:
                raise InsufficientStockError(
                    "One or more cart items do not have sufficient available stock.",
                    details=shortages,
                )

            items_out: list[CheckoutLinePreviewResponse] = []
            for idx, (item, product, _cat, _tax, _inv) in enumerate(prepared.rows):
                priced = prepared.breakdown.lines[idx]
                items_out.append(
                    CheckoutLinePreviewResponse(
                        product_id=product.id,
                        sku=product.sku,
                        name=product.name,
                        pricing_unit=PricingUnit(product.pricing_unit),
                        unit_display_label=product.unit_display_label,
                        ordered_qty=priced.ordered_qty,
                        unit_price_incl_vat=priced.unit_price_incl_vat,
                        merchandise_gross_incl_vat=priced.merchandise_gross_incl_vat,
                        discount_allocated=priced.discount_allocated,
                        discounted_merchandise_incl_vat=priced.discounted_merchandise_incl_vat,
                        vat_rate=priced.vat_rate,
                        vat_amount=priced.vat_amount,
                        unit_deposit_eur=priced.unit_deposit_eur,
                        deposit_amount=priced.deposit_amount,
                        line_total=priced.line_total,
                        substitution_pref=SubstitutionPreference(item.substitution_pref),
                    )
                )

            return CheckoutPreviewResponse(
                fulfilment_type=payload.fulfilment_type,
                slot_id=slot.id,
                address_id=prepared.address.id if prepared.address is not None else None,
                normalized_eircode=prepared.normalized_eircode,
                promo_code=prepared.promo_code,
                items=items_out,
                vat_buckets=[
                    CheckoutVatBucketResponse(
                        vat_rate=b.vat_rate,
                        merchandise_gross_incl_vat=b.merchandise_gross_incl_vat,
                        merchandise_net_excl_vat=b.merchandise_net_excl_vat,
                        merchandise_vat_amount=b.merchandise_vat_amount,
                    )
                    for b in prepared.breakdown.vat_buckets
                ],
                subtotal_incl_vat=prepared.breakdown.subtotal_incl_vat,
                discount_amount=prepared.promo_discount_amount,
                loyalty_points_to_redeem=prepared.loyalty_points_to_redeem,
                loyalty_discount_amount=prepared.loyalty_discount_amount,
                loyalty_available_points=prepared.loyalty_available_points,
                loyalty_max_redeemable_points=prepared.loyalty_max_redeemable_points,
                estimated_points_earned=prepared.estimated_points_earned,
                loyalty_program_enabled=prepared.loyalty_program_enabled,
                delivery_fee_incl_vat=prepared.breakdown.delivery_fee_incl_vat,
                delivery_fee_vat=prepared.breakdown.delivery_fee_vat,
                deposit_total=prepared.breakdown.deposit_total,
                vat_total=prepared.breakdown.vat_total,
                total_amount=prepared.breakdown.total_amount,
                tax_config_confirmed=True,
                min_order_eur=prepared.min_order_eur,
                meets_min_order=True,
                free_delivery_applied=prepared.free_delivery_applied,
            )

    async def _run_phase_a_tx1(
        self,
        *,
        user_id: UUID,
        payload: CheckoutConfirmRequest,
        idempotency_key: str,
        request_hash: str,
        now: datetime,
    ) -> CheckoutConfirmResponse | _PendingOrderContext:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)

            inserted_new = await repo.try_insert_idempotency_in_progress(
                IdempotencyKeyModel(
                    id=uuid4(),
                    key=idempotency_key,
                    user_id=user_id,
                    endpoint=CHECKOUT_CONFIRM_ENDPOINT,
                    request_hash=request_hash,
                    status=IdempotencyStatus.IN_PROGRESS.value,
                    created_at=now,
                    expires_at=now + _IDEMPOTENCY_TTL,
                )
            )
            if not inserted_new:
                existing = await repo.get_idempotency_for_update(
                    user_id=user_id,
                    endpoint=CHECKOUT_CONFIRM_ENDPOINT,
                    key=idempotency_key,
                )
                assert existing is not None

                if existing.status == IdempotencyStatus.COMPLETED.value:
                    if existing.expires_at <= now:
                        # Reset expired COMPLETED idempotency record in-place for key reuse
                        existing.request_hash = request_hash
                        existing.status = IdempotencyStatus.IN_PROGRESS.value
                        existing.response_status = None
                        existing.response_body = None
                        existing.created_at = now
                        existing.expires_at = now + _IDEMPOTENCY_TTL
                    else:
                        if existing.request_hash != request_hash:
                            await uow.rollback()
                            raise IdempotencyConflictError()
                        if (
                            existing.response_status in (402, 422)
                            and isinstance(existing.response_body, dict)
                            and isinstance(existing.response_body.get("error"), dict)
                        ):
                            err_obj = existing.response_body["error"]
                            await uow.commit()
                            raise PaymentRejectedError(
                                str(err_obj.get("message") or "Payment was rejected."),
                                code=str(err_obj.get("code") or "PAYMENT_REJECTED"),
                                details=(
                                    list(err_obj["details"])
                                    if isinstance(err_obj.get("details"), list)
                                    else []
                                ),
                            )
                        await uow.commit()
                        return CheckoutConfirmResponse.model_validate(existing.response_body)
                else:
                    if existing.request_hash != request_hash:
                        await uow.rollback()
                        raise IdempotencyConflictError()

                    # IN_PROGRESS: check order outcome (confirmed/cancelled/uncertain/stale)
                    has_order = (
                        existing.response_body is not None and "order_id" in existing.response_body
                    )
                    if has_order:
                        assert existing.response_body is not None
                        order_id = UUID(str(existing.response_body["order_id"]))
                        order = await repo.get_order_by_id(order_id)
                        if order is None:
                            await uow.rollback()
                            raise ExternalServiceUnavailableError(
                                "Pending order could not be located for recovery.",
                                code="PAYMENT_STATUS_UNCERTAIN",
                            )
                        if order.status == OrderStatus.CANCELLED.value:
                            err_payload: dict[str, Any] = {
                                "error": {
                                    "code": "PAYMENT_REJECTED",
                                    "message": (
                                        "Order payment failed or expired; holds were released."
                                    ),
                                    "details": [{"order_id": str(order_id)}],
                                }
                            }
                            existing.status = IdempotencyStatus.COMPLETED.value
                            existing.response_status = 422
                            existing.response_body = err_payload
                            await uow.commit()
                            raise PaymentRejectedError(
                                err_payload["error"]["message"],
                                details=[{"order_id": str(order_id)}],
                            )
                        if order.status != OrderStatus.PENDING_PAYMENT.value:
                            payment = await repo.get_payment_by_order_id(order_id)
                            if payment is not None:
                                reservations = await repo.get_stock_reservations_for_order(order_id)
                                addr_raw = existing.response_body.get("address_id")
                                recovered_resp = await build_confirm_response_for_order(
                                    repo,
                                    order=order,
                                    payment=payment,
                                    reservations=reservations,
                                    client_secret=f"{payment.stripe_payment_intent_id}_recovered",
                                    address_id=UUID(str(addr_raw)) if addr_raw else None,
                                )
                                existing.status = IdempotencyStatus.COMPLETED.value
                                existing.response_status = 201
                                existing.response_body = recovered_resp.model_dump(mode="json")
                                await uow.commit()
                                return recovered_resp

                        stale_crash = (
                            existing.created_at is not None
                            and now >= existing.created_at + timedelta(seconds=30)
                        )
                        if existing.response_status == 503 or stale_crash:
                            existing.response_status = None
                            reservations = await repo.get_stock_reservations_for_order(order_id)
                            expires_at = (
                                reservations[0].expires_at if reservations else order.created_at
                            )
                            ctx = _PendingOrderContext(
                                order=order,
                                address_id=(
                                    UUID(str(existing.response_body["address_id"]))
                                    if existing.response_body.get("address_id")
                                    else None
                                ),
                                normalized_eircode=existing.response_body.get("normalized_eircode"),
                                pickup_code=existing.response_body.get("pickup_code"),
                                promo_code=existing.response_body.get("promo_code"),
                                reservation_expires_at=expires_at,
                            )
                            await uow.commit()
                            return ctx

                        await uow.rollback()
                        raise IdempotencyInProgressError()

                    if existing.expires_at <= now:
                        # Orphan expired IN_PROGRESS key with no linked pending order
                        existing.request_hash = request_hash
                        existing.status = IdempotencyStatus.IN_PROGRESS.value
                        existing.response_status = None
                        existing.response_body = None
                        existing.created_at = now
                        existing.expires_at = now + _IDEMPOTENCY_TTL
                    else:
                        await uow.rollback()
                        raise IdempotencyInProgressError()

            prepared = await self._prepare_checkout(
                repo,
                user_id=user_id,
                payload=payload,
                now=now,
                lock_cart=True,
            )

            order_id = uuid4()
            order_number = _generate_order_number(now)
            reservation_expires_at = now + _RESERVATION_TTL

            # Global lock order Step 1: Lock fulfilment_slots FOR UPDATE before INSERT INTO orders.
            # PostgreSQL acquires FK FOR KEY SHARE on referenced rows during INSERT INTO orders,
            # so locking FOR UPDATE beforehand prevents concurrent lock-upgrade deadlocks.
            slot = await repo.get_slot_by_id(payload.slot_id, for_update=True)
            if slot is None:
                raise NotFoundError("Fulfilment slot not found.", code="SLOT_NOT_FOUND")
            assert_slot_bookable(slot, now=now, expected_slot_type=payload.fulfilment_type)
            slot.reserved_count += 1

            # Global lock order Step 2: Lock inventory_items FOR UPDATE ORDER BY product_id ASC
            sorted_rows = sorted(
                enumerate(prepared.rows),
                key=lambda pair: pair[1][0].product_id,
            )
            inventories = await repo.lock_inventory_items_ordered(
                [row[0].product_id for _idx, row in sorted_rows]
            )

            shortages: list[dict[str, Any]] = []
            for _idx, (item, product, _cat, _tax, _stale_inv) in sorted_rows:
                inv = inventories.get(product.id)
                available = (
                    max(_ZERO_QTY, inv.on_hand_qty - inv.reserved_qty).quantize(_QTY_SCALE)
                    if inv is not None
                    else _ZERO_QTY
                )
                requested = item.quantity.quantize(_QTY_SCALE)
                if inv is None or available < requested:
                    shortages.append(
                        {
                            "product_id": str(product.id),
                            "sku": product.sku,
                            "requested_qty": str(requested),
                            "available_qty": str(available),
                        }
                    )
            if shortages:
                raise InsufficientStockError(
                    "One or more cart items do not have sufficient available stock.",
                    details=shortages,
                )

            new_reservations: list[StockReservationModel] = []
            for _idx, (item, product, _cat, _tax, _stale_inv) in sorted_rows:
                inv = inventories[product.id]
                requested = item.quantity.quantize(_QTY_SCALE)
                inv.reserved_qty = (inv.reserved_qty + requested).quantize(_QTY_SCALE)
                inv.version = (inv.version or 0) + 1
                inv.updated_at = now
                new_reservations.append(
                    StockReservationModel(
                        id=uuid4(),
                        order_id=order_id,
                        product_id=product.id,
                        qty=requested,
                        status=StockReservationStatus.ACTIVE.value,
                        expires_at=reservation_expires_at,
                        created_at=now,
                    )
                )

            # Global lock order Step 3: Lock promotions FOR UPDATE (if promo applied)
            # before INSERT INTO orders.
            redemption_to_add: PromotionRedemptionModel | None = None
            if prepared.promo_code is not None:
                promo = await repo.get_promotion_by_code(prepared.promo_code, for_update=True)
                if promo is None:
                    raise NotFoundError("Promotion code was not found.", code="PROMO_NOT_FOUND")
                redemptions = await repo.count_customer_redemptions(promo.id, prepared.profile.id)
                line_grosses = [
                    line.merchandise_gross_incl_vat for line in prepared.breakdown.lines
                ]
                recheck = evaluate_promotion_eligibility(
                    promo=promo,
                    requested_code=promo.code,
                    line_merchandise_grosses=line_grosses,
                    customer_redemptions=redemptions,
                    now=now,
                )
                if not recheck.eligible:
                    raise ValidationDomainError(
                        recheck.message or "Promotion code is no longer eligible.",
                        code=recheck.reason_code or "PROMO_INELIGIBLE",
                    )
                promo.current_uses += 1
                redemption_to_add = PromotionRedemptionModel(
                    id=uuid4(),
                    promotion_id=promo.id,
                    customer_id=prepared.profile.id,
                    order_id=order_id,
                    discount_applied_eur=prepared.promo_discount_amount,
                    created_at=now,
                )

            # Global lock order Step 3b: Lock loyalty_accounts FOR UPDATE (if points redeemed)
            # before INSERT INTO orders.
            locked_loyalty_account = None
            if prepared.loyalty_points_to_redeem > 0:
                tx_session = getattr(repo, "_session", None)
                if not isinstance(tx_session, AsyncSession):
                    raise ValidationDomainError(
                        "Loyalty redemption requires a persistent database session.",
                        code="LOYALTY_UNAVAILABLE",
                    )
                from app.modules.loyalty.service import reserve_checkout_loyalty_in_tx

                reserved_pair = await reserve_checkout_loyalty_in_tx(
                    tx_session,
                    customer_id=prepared.profile.id,
                    points_to_redeem=prepared.loyalty_points_to_redeem,
                    now=now,
                )
                if reserved_pair is not None:
                    locked_loyalty_account = reserved_pair[0]

            # Global lock order Step 4: Insert PENDING_PAYMENT Order row and flush
            order = OrderModel(
                id=order_id,
                order_number=order_number,
                customer_id=prepared.profile.id,
                slot_id=payload.slot_id,
                promotion_id=prepared.promo_id,
                fulfilment_type=payload.fulfilment_type.value,
                status=OrderStatus.PENDING_PAYMENT.value,
                subtotal_incl_vat=prepared.breakdown.subtotal_incl_vat,
                discount_amount=prepared.promo_discount_amount,
                loyalty_points_redeemed=prepared.loyalty_points_to_redeem,
                loyalty_discount_amount=prepared.loyalty_discount_amount,
                delivery_fee_incl_vat=prepared.breakdown.delivery_fee_incl_vat,
                delivery_fee_vat=prepared.breakdown.delivery_fee_vat,
                deposit_total=prepared.breakdown.deposit_total,
                vat_total=prepared.breakdown.vat_total,
                total_amount=prepared.breakdown.total_amount,
                customer_notes=payload.customer_notes,
                version=1,
                created_at=now,
                updated_at=now,
            )
            await repo.add_order(order)
            await repo.flush()

            # Global lock order Step 5: Persist child rows
            # (stock_reservations ASC, redemptions, loyalty debit, items, history).
            if redemption_to_add is not None:
                await repo.add_promotion_redemption(redemption_to_add)
            if locked_loyalty_account is not None and prepared.loyalty_points_to_redeem > 0:
                tx_session = getattr(repo, "_session", None)
                if isinstance(tx_session, AsyncSession):
                    from app.modules.loyalty.service import record_checkout_loyalty_debit_in_tx

                    await record_checkout_loyalty_debit_in_tx(
                        tx_session,
                        account=locked_loyalty_account,
                        order_id=order_id,
                        order_number=order_number,
                        points_to_redeem=prepared.loyalty_points_to_redeem,
                        discount_eur=prepared.loyalty_discount_amount,
                        now=now,
                    )
            await repo.add_stock_reservations(new_reservations)

            # Persist immutable order line snapshots
            order_items: list[OrderItemModel] = []
            for idx, (item, product, _cat, tax_category, _inv) in enumerate(prepared.rows):
                priced = prepared.breakdown.lines[idx]
                order_items.append(
                    OrderItemModel(
                        id=uuid4(),
                        order_id=order_id,
                        product_id=product.id,
                        product_name_snapshot=product.name,
                        sku_snapshot=product.sku,
                        tax_category_code_snapshot=tax_category.code,
                        pricing_unit=product.pricing_unit,
                        ordered_qty=priced.ordered_qty,
                        picked_qty=None,
                        actual_weight_grams=None,
                        unit_price_incl_vat=priced.unit_price_incl_vat,
                        discount_allocated=priced.discount_allocated,
                        vat_rate=priced.vat_rate,
                        vat_amount=priced.vat_amount,
                        deposit_amount=priced.deposit_amount,
                        line_total=priced.line_total,
                        substitution_pref=item.substitution_pref,
                        pick_status=PickStatus.PENDING.value,
                    )
                )
            await repo.add_order_items(order_items)

            await repo.add_order_status_history(
                OrderStatusHistoryModel(
                    id=uuid4(),
                    order_id=order_id,
                    from_status=None,
                    to_status=OrderStatus.PENDING_PAYMENT.value,
                    changed_by_user_id=user_id,
                    reason="Checkout initiated; reservations active awaiting payment.",
                    created_at=now,
                )
            )

            pickup_code: str | None = None
            if payload.fulfilment_type == FulfilmentType.DELIVERY:
                assert prepared.address is not None
                recipient_name = (
                    f"{prepared.profile.first_name} {prepared.profile.last_name}".strip()
                )
                await repo.add_delivery_fulfilment(
                    DeliveryFulfilmentModel(
                        id=uuid4(),
                        order_id=order_id,
                        recipient_name=recipient_name,
                        phone=prepared.profile.phone,
                        line_1=prepared.address.line_1,
                        line_2=prepared.address.line_2,
                        city=prepared.address.city,
                        county=prepared.address.county,
                        eircode=prepared.address.eircode,
                        delivery_notes=prepared.address.delivery_notes,
                        status=DeliveryFulfilmentStatus.PENDING.value,
                    )
                )
            else:
                pickup_code = await _generate_unique_pickup_code(repo)
                await repo.add_collection_fulfilment(
                    CollectionFulfilmentModel(
                        id=uuid4(),
                        order_id=order_id,
                        pickup_code=pickup_code,
                        status=CollectionFulfilmentStatus.STAGING.value,
                    )
                )

            # Clear cart inside Tx1 while cart lock is held so parallel requests with distinct
            # Idempotency-Keys cannot double-order from the same cart.
            cart = await repo.get_cart_by_customer_id(prepared.profile.id, for_update=True)
            if cart is not None:
                await repo.clear_cart_items(cart.id)
                cart.promo_code = None
                cart.updated_at = now

            idem = await repo.get_idempotency_for_update(
                user_id=user_id,
                endpoint=CHECKOUT_CONFIRM_ENDPOINT,
                key=idempotency_key,
            )
            assert idem is not None
            idem.response_body = {
                "order_id": str(order_id),
                "address_id": str(prepared.address.id) if prepared.address is not None else None,
                "normalized_eircode": prepared.normalized_eircode,
                "pickup_code": pickup_code,
                "promo_code": prepared.promo_code,
            }

            await uow.commit()

            return _PendingOrderContext(
                order=order,
                address_id=prepared.address.id if prepared.address is not None else None,
                normalized_eircode=prepared.normalized_eircode,
                pickup_code=pickup_code,
                promo_code=prepared.promo_code,
                reservation_expires_at=reservation_expires_at,
            )

    async def _run_compensate_phase_b_tx(
        self,
        *,
        user_id: UUID,
        idempotency_key: str,
        order_id: UUID,
        error: PaymentRejectedError,
        now: datetime,
    ) -> None:
        err_body: dict[str, Any] = {
            "error": {
                "code": error.code,
                "message": error.message,
                "details": error.details or [{"order_id": str(order_id)}],
            }
        }
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            await release_pending_order_holds(
                repo,
                order_id=order_id,
                now=now,
                target_reservation_status=StockReservationStatus.RELEASED,
                target_payment_status=PaymentStatus.FAILED,
                payment_intent_id=None,
                history_reason=f"Definitive payment rejection in checkout Phase B: {error.message}",
                audit_action="PAYMENT_PHASE_B_COMPENSATED",
                actor_user_id=user_id,
                idempotency_key=idempotency_key,
                idempotency_user_id=user_id,
                idempotency_error_response=(422, err_body),
            )
            await uow.commit()

    async def _mark_phase_b_uncertain(
        self,
        *,
        user_id: UUID,
        idempotency_key: str,
        order_id: UUID,
    ) -> None:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            idem = await repo.get_idempotency_for_update(
                user_id=user_id,
                endpoint=CHECKOUT_CONFIRM_ENDPOINT,
                key=idempotency_key,
            )
            if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
                idem.response_status = 503
                body = dict(idem.response_body or {})
                body["order_id"] = str(order_id)
                idem.response_body = body
                await uow.commit()

    async def _run_phase_c_tx2(
        self,
        *,
        user_id: UUID,
        idempotency_key: str,
        ctx: _PendingOrderContext,
        payment_intent_id: str,
        client_secret: str,
        payment_status: str,
        now: datetime,
    ) -> CheckoutConfirmResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(ctx.order.id, for_update=True)
            assert order is not None

            existing_payment = await repo.get_payment_by_order_id(order.id, for_update=True)
            if existing_payment is None:
                await repo.add_payment(
                    PaymentModel(
                        id=uuid4(),
                        order_id=order.id,
                        stripe_payment_intent_id=payment_intent_id,
                        status=payment_status,
                        amount_authorized=order.total_amount,
                        amount_captured=ZERO_EUR,
                        amount_refunded=ZERO_EUR,
                        currency="EUR",
                        created_at=now,
                        updated_at=now,
                    )
                )
            else:
                existing_payment.stripe_payment_intent_id = payment_intent_id
                existing_payment.status = payment_status
                existing_payment.updated_at = now

            confirm_response = CheckoutConfirmResponse(
                order_id=order.id,
                order_number=order.order_number,
                status=OrderStatus(order.status),
                fulfilment_type=FulfilmentType(order.fulfilment_type),
                slot_id=order.slot_id,
                address_id=ctx.address_id,
                normalized_eircode=ctx.normalized_eircode,
                pickup_code=ctx.pickup_code,
                promo_code=ctx.promo_code,
                subtotal_incl_vat=order.subtotal_incl_vat,
                discount_amount=order.discount_amount,
                loyalty_points_redeemed=order.loyalty_points_redeemed,
                loyalty_discount_amount=order.loyalty_discount_amount,
                estimated_points_earned=0,
                delivery_fee_incl_vat=order.delivery_fee_incl_vat,
                delivery_fee_vat=order.delivery_fee_vat,
                deposit_total=order.deposit_total,
                vat_total=order.vat_total,
                total_amount=order.total_amount,
                payment_intent_id=payment_intent_id,
                client_secret=client_secret,
                payment_status=(
                    PaymentStatus(existing_payment.status)
                    if existing_payment is not None
                    else PaymentStatus(payment_status)
                ),
                reservation_expires_at=ctx.reservation_expires_at,
                created_at=order.created_at,
            )

            idem = await repo.get_idempotency_for_update(
                user_id=user_id,
                endpoint=CHECKOUT_CONFIRM_ENDPOINT,
                key=idempotency_key,
            )
            assert idem is not None
            idem.status = IdempotencyStatus.COMPLETED.value
            idem.response_status = 201
            idem.response_body = confirm_response.model_dump(mode="json")

            await uow.commit()
            return confirm_response

    async def confirm_checkout(
        self,
        user_id: UUID,
        payload: CheckoutConfirmRequest,
        *,
        idempotency_key: str | None,
    ) -> CheckoutConfirmResponse:
        """Execute two-phase idempotent checkout (`Tx1 -> Phase B -> Tx2`)."""
        clean_key = self._normalize_idempotency_key(idempotency_key)
        request_hash = _compute_request_hash(payload)
        now = self._now_fn()

        phase_a_result = await self._run_phase_a_tx1(
            user_id=user_id,
            payload=payload,
            idempotency_key=clean_key,
            request_hash=request_hash,
            now=now,
        )
        if isinstance(phase_a_result, CheckoutConfirmResponse):
            return phase_a_result

        ctx = phase_a_result
        try:
            gateway_result = await self._payment_gateway.initiate_payment(
                order_id=ctx.order.id,
                order_number=ctx.order.order_number,
                amount_eur=ctx.order.total_amount,
                amount_cents=to_stripe_cents(ctx.order.total_amount),
                currency="EUR",
                idempotency_key=f"pi_create_{ctx.order.id}",
            )
        except PaymentRejectedError as exc:
            await self._run_compensate_phase_b_tx(
                user_id=user_id,
                idempotency_key=clean_key,
                order_id=ctx.order.id,
                error=exc,
                now=self._now_fn(),
            )
            raise
        except ExternalServiceUnavailableError as exc:
            await self._mark_phase_b_uncertain(
                user_id=user_id,
                idempotency_key=clean_key,
                order_id=ctx.order.id,
            )
            raise ExternalServiceUnavailableError(
                exc.message,
                code="PAYMENT_STATUS_UNCERTAIN",
                details=[{"order_id": str(ctx.order.id)}],
            ) from exc
        except (TimeoutError, OSError) as exc:
            await self._mark_phase_b_uncertain(
                user_id=user_id,
                idempotency_key=clean_key,
                order_id=ctx.order.id,
            )
            raise ExternalServiceUnavailableError(
                (
                    "Payment initiation status is uncertain; retry safely with the same "
                    "Idempotency-Key."
                ),
                code="PAYMENT_STATUS_UNCERTAIN",
                details=[{"order_id": str(ctx.order.id)}],
            ) from exc

        return await self._run_phase_c_tx2(
            user_id=user_id,
            idempotency_key=clean_key,
            ctx=ctx,
            payment_intent_id=gateway_result.payment_intent_id,
            client_secret=gateway_result.client_secret,
            payment_status=gateway_result.payment_status.value,
            now=self._now_fn(),
        )
