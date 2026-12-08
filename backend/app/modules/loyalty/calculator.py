from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from uuid import UUID

from app.core.exceptions import ValidationDomainError
from app.core.money import ZERO_EUR, quantize_eur
from app.modules.loyalty.models import LoyaltyConfigModel
from app.modules.orders.models import (
    OrderItemModel,
    OrderModel,
    PickStatus,
    SubstitutionRecordModel,
)

_STRIPE_MIN_CHARGE_EUR = Decimal("0.50")


@dataclass(frozen=True, slots=True)
class LoyaltyRedemptionQuote:
    """Validated redemption deduction quoted for a checkout basket."""

    points_to_redeem: int
    loyalty_discount_eur: Decimal
    max_redeemable_points_for_order: int
    max_redeemable_eur_for_order: Decimal


def max_redeemable_for_basket(
    *,
    config: LoyaltyConfigModel,
    account_balance: int,
    merchandise_after_promo_eur: Decimal,
) -> tuple[int, Decimal]:
    """Compute the maximum points and EUR discount eligible on a basket."""
    clean_merch = max(ZERO_EUR, quantize_eur(merchandise_after_promo_eur))
    if not config.is_enabled or clean_merch <= ZERO_EUR or account_balance <= 0:
        return (0, ZERO_EUR)

    pct_cap_eur = quantize_eur(
        (clean_merch * Decimal(config.max_redeem_pct_of_merchandise)) / Decimal("100")
    )
    cap_eur = min(clean_merch, pct_cap_eur)
    cap_points_by_order = int(
        (cap_eur * Decimal(config.redeem_points_per_eur)).to_integral_value(rounding=ROUND_FLOOR)
    )
    available_points = max(0, account_balance)
    max_points = min(available_points, cap_points_by_order)
    if max_points < config.min_redeem_points or max_points <= 0:
        return (0, ZERO_EUR)

    max_eur = quantize_eur(Decimal(max_points) / Decimal(config.redeem_points_per_eur))
    return (max_points, min(cap_eur, max_eur))


def calculate_loyalty_redemption_quote(
    *,
    config: LoyaltyConfigModel,
    account_balance: int,
    requested_points: int,
    merchandise_after_promo_eur: Decimal,
    delivery_and_drs_eur: Decimal = ZERO_EUR,
) -> LoyaltyRedemptionQuote:
    """Validate and convert requested loyalty points into a merchandise-only EUR discount."""
    clean_merch = max(ZERO_EUR, quantize_eur(merchandise_after_promo_eur))
    clean_extras = max(ZERO_EUR, quantize_eur(delivery_and_drs_eur))
    max_points, max_eur = max_redeemable_for_basket(
        config=config,
        account_balance=account_balance,
        merchandise_after_promo_eur=clean_merch,
    )

    if requested_points < 0:
        raise ValidationDomainError(
            "Loyalty points to redeem cannot be negative.",
            code="INVALID_LOYALTY_POINTS",
        )
    if requested_points == 0:
        return LoyaltyRedemptionQuote(
            points_to_redeem=0,
            loyalty_discount_eur=ZERO_EUR,
            max_redeemable_points_for_order=max_points,
            max_redeemable_eur_for_order=max_eur,
        )

    if not config.is_enabled:
        raise ValidationDomainError(
            "Loyalty points redemption is currently disabled.",
            code="LOYALTY_PROGRAM_DISABLED",
        )
    if requested_points < config.min_redeem_points:
        raise ValidationDomainError(
            f"At least {config.min_redeem_points} loyalty points are required to redeem.",
            code="LOYALTY_BELOW_MIN_POINTS",
        )
    available_balance = max(0, account_balance)
    if requested_points > available_balance:
        raise ValidationDomainError(
            "Requested loyalty points exceed your available balance.",
            code="INSUFFICIENT_LOYALTY_POINTS",
        )

    discount_eur = quantize_eur(Decimal(requested_points) / Decimal(config.redeem_points_per_eur))
    if discount_eur <= ZERO_EUR:
        raise ValidationDomainError(
            "Requested loyalty points must yield at least EUR 0.01.",
            code="INVALID_LOYALTY_POINTS",
        )

    pct_cap_eur = quantize_eur(
        (clean_merch * Decimal(config.max_redeem_pct_of_merchandise)) / Decimal("100")
    )
    allowed_merch_cap = min(clean_merch, pct_cap_eur)
    if discount_eur > allowed_merch_cap:
        raise ValidationDomainError(
            (
                f"Loyalty redemption discount (EUR {discount_eur:.2f}) exceeds the maximum "
                f"EUR {allowed_merch_cap:.2f} allowed for this basket."
            ),
            code="LOYALTY_EXCEEDS_ORDER_LIMIT",
        )

    payable_after_loyalty = quantize_eur((clean_merch - discount_eur) + clean_extras)
    if ZERO_EUR < payable_after_loyalty < _STRIPE_MIN_CHARGE_EUR:
        raise ValidationDomainError(
            (
                "Remaining payable order total after loyalty redemption must be at least "
                "EUR 0.50 (or EUR 0.00)."
            ),
            code="LOYALTY_BELOW_STRIPE_MINIMUM",
        )

    return LoyaltyRedemptionQuote(
        points_to_redeem=requested_points,
        loyalty_discount_eur=discount_eur,
        max_redeemable_points_for_order=max_points,
        max_redeemable_eur_for_order=max_eur,
    )


def calculate_earned_points(
    qualifying_amount_eur: Decimal,
    earn_points_per_eur: Decimal,
) -> int:
    """Compute integer earned points floored from qualifying merchandise EUR."""
    clean_amount = max(ZERO_EUR, quantize_eur(qualifying_amount_eur))
    if clean_amount <= ZERO_EUR or earn_points_per_eur <= Decimal("0"):
        return 0
    raw = clean_amount * earn_points_per_eur
    return int(raw.to_integral_value(rounding=ROUND_FLOOR))


def calculate_order_qualifying_merchandise(
    *,
    order: OrderModel,
    items: Sequence[OrderItemModel],
    substitutions: Sequence[SubstitutionRecordModel],
) -> Decimal:
    """Compute net fulfilled merchandise after promo + loyalty discounts, excluding DRS/delivery."""
    subs_by_item_id: dict[UUID, SubstitutionRecordModel] = {
        sub.order_item_id: sub for sub in substitutions
    }
    fulfilled_merch = ZERO_EUR
    for item in items:
        orig_disc_merch = max(ZERO_EUR, quantize_eur(item.line_total - item.deposit_amount))
        if item.pick_status == PickStatus.OUT_OF_STOCK.value:
            continue
        if item.pick_status == PickStatus.PICKED.value:
            if (
                item.picked_qty is not None
                and item.picked_qty < item.ordered_qty
                and item.ordered_qty > Decimal("0")
            ):
                ratio_merch = quantize_eur((orig_disc_merch * item.picked_qty) / item.ordered_qty)
                fulfilled_merch += min(orig_disc_merch, max(ZERO_EUR, ratio_merch))
            else:
                fulfilled_merch += orig_disc_merch
        elif item.pick_status == PickStatus.SUBSTITUTED.value:
            sub = subs_by_item_id.get(item.id)
            sub_refund = quantize_eur(sub.refund_delta_eur) if sub is not None else ZERO_EUR
            fulfilled_merch += max(ZERO_EUR, quantize_eur(orig_disc_merch - sub_refund))

    loyalty_discount = (
        order.loyalty_discount_amount if order.loyalty_discount_amount is not None else ZERO_EUR
    )
    order_cap = max(
        ZERO_EUR,
        quantize_eur(order.subtotal_incl_vat - order.discount_amount - loyalty_discount),
    )
    return min(order_cap, quantize_eur(fulfilled_merch))


def calculate_incremental_earn_reversal(
    *,
    earned_points: int,
    qualifying_order_merchandise_eur: Decimal,
    net_paid_at_completion_eur: Decimal,
    already_reversed_points: int,
    cumulative_non_picking_refunds_eur: Decimal,
    cumulative_item_merchandise_refunded_eur: Decimal | None = None,
) -> tuple[int, Decimal]:
    """Compute incremental loyalty points to reverse for a committed post-completion refund.

    Returns `(points_to_reverse, refund_qualifying_merchandise_eur)`.
    Uses cumulative proportional scaling so consecutive partial refunds leave zero rounding drift.
    """
    remaining_points = max(0, earned_points - max(0, already_reversed_points))
    if remaining_points == 0 or earned_points <= 0 or qualifying_order_merchandise_eur <= ZERO_EUR:
        return (0, ZERO_EUR)

    clean_qualifying = quantize_eur(qualifying_order_merchandise_eur)
    clean_paid = max(ZERO_EUR, quantize_eur(net_paid_at_completion_eur))
    clean_cum_refund = max(ZERO_EUR, quantize_eur(cumulative_non_picking_refunds_eur))

    if clean_paid > ZERO_EUR and clean_cum_refund >= clean_paid:
        return (remaining_points, clean_qualifying)

    if cumulative_item_merchandise_refunded_eur is not None:
        effective_refunded_merch = min(
            clean_qualifying,
            max(ZERO_EUR, quantize_eur(cumulative_item_merchandise_refunded_eur)),
        )
    elif clean_paid > ZERO_EUR:
        effective_refunded_merch = min(
            clean_qualifying,
            quantize_eur((clean_cum_refund * clean_qualifying) / clean_paid),
        )
    else:
        effective_refunded_merch = ZERO_EUR

    if effective_refunded_merch <= ZERO_EUR:
        return (0, ZERO_EUR)

    target_total_reversed = min(
        earned_points,
        int(
            (
                (Decimal(earned_points) * effective_refunded_merch) / clean_qualifying
            ).to_integral_value(rounding=ROUND_HALF_UP)
        ),
    )
    incremental_points = max(0, target_total_reversed - max(0, already_reversed_points))
    return (incremental_points, effective_refunded_merch)
