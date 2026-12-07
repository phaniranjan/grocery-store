from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from app.core.exceptions import ValidationDomainError
from app.core.money import allocate_proportional_discount, quantize_eur, to_decimal
from app.modules.promotions.models import DiscountType, PromotionLifecycleStatus, PromotionModel

ZERO_EUR = Decimal("0.00")
HUNDRED = Decimal("100")


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True)
class PromotionCalculationResult:
    """Exact-cent promotional discount and largest-remainder per-line allocation."""

    merchandise_subtotal_incl_vat: Decimal
    discount_amount: Decimal
    line_allocations: list[Decimal]
    discounted_subtotal_incl_vat: Decimal


@dataclass(frozen=True)
class PromotionEligibilityEvaluation:
    """Outcome of checking promo eligibility and proportional line discount allocation."""

    eligible: bool
    code: str
    reason_code: str | None
    message: str | None
    discount_type: DiscountType | None
    discount_value: Decimal | None
    merchandise_subtotal_incl_vat: Decimal
    discount_amount: Decimal
    line_allocations: list[Decimal]
    discounted_subtotal_incl_vat: Decimal


def normalize_promo_code(code: str) -> str:
    """Normalize a promotional code consistently for case-insensitive matching."""
    return code.strip().upper()


def compute_promotion_lifecycle_status(
    promo: PromotionModel,
    *,
    now: datetime,
) -> PromotionLifecycleStatus:
    """Derive a promotion's operational status from active flag, caps, and schedule window."""
    if not promo.is_active:
        return PromotionLifecycleStatus.INACTIVE
    if promo.max_total_uses is not None and promo.current_uses >= promo.max_total_uses:
        return PromotionLifecycleStatus.EXHAUSTED
    now_utc = _ensure_utc(now)
    if now_utc < _ensure_utc(promo.starts_at):
        return PromotionLifecycleStatus.SCHEDULED
    if now_utc >= _ensure_utc(promo.ends_at):
        return PromotionLifecycleStatus.EXPIRED
    return PromotionLifecycleStatus.LIVE


def calculate_promotion_discount(
    *,
    discount_type: DiscountType | str,
    discount_value: Decimal,
    line_merchandise_grosses: Sequence[Decimal],
    max_discount_eur: Decimal | None = None,
) -> PromotionCalculationResult:
    """Compute a promotional discount over eligible merchandise lines only.

    Irish Re-turn DRS deposits and delivery fees are strictly excluded from
    promotional discounting by operating solely on line merchandise grosses.
    The resulting basket discount is apportioned across merchandise lines using
    largest-remainder penny allocation so SUM(line_allocations) == discount_amount.
    """
    dtype = DiscountType(discount_type)
    dvalue = to_decimal(discount_value)
    if dvalue <= ZERO_EUR:
        raise ValidationDomainError(
            "Promotion discount_value must be greater than zero.",
            code="INVALID_PROMOTION_VALUE",
        )
    dvalue_q = quantize_eur(dvalue)
    if dvalue_q != dvalue:
        raise ValidationDomainError(
            "Promotion discount_value cannot exceed 2 decimal places.",
            code="INVALID_PROMOTION_VALUE",
        )
    if dtype == DiscountType.PERCENTAGE and dvalue_q > Decimal("100.00"):
        raise ValidationDomainError(
            "Percentage promotion discount_value cannot exceed 100.00%.",
            code="INVALID_PROMOTION_VALUE",
        )

    cap_q: Decimal | None = None
    if max_discount_eur is not None:
        cap = to_decimal(max_discount_eur)
        if cap <= ZERO_EUR:
            raise ValidationDomainError(
                "Promotion max_discount_eur must be greater than zero.",
                code="INVALID_PROMOTION_VALUE",
            )
        cap_q = quantize_eur(cap)
        if cap_q != cap:
            raise ValidationDomainError(
                "Promotion max_discount_eur cannot exceed 2 decimal places.",
                code="INVALID_PROMOTION_VALUE",
            )

    normalized_lines: list[Decimal] = []
    for raw_line in line_merchandise_grosses:
        line_dec = to_decimal(raw_line)
        if line_dec < ZERO_EUR:
            raise ValidationDomainError(
                "Merchandise line gross cannot be negative.",
                code="INVALID_LINE_AMOUNT",
            )
        normalized_lines.append(quantize_eur(line_dec))

    merchandise_subtotal = quantize_eur(sum(normalized_lines, ZERO_EUR))
    if not normalized_lines or merchandise_subtotal <= ZERO_EUR:
        return PromotionCalculationResult(
            merchandise_subtotal_incl_vat=ZERO_EUR,
            discount_amount=ZERO_EUR,
            line_allocations=[ZERO_EUR for _ in normalized_lines],
            discounted_subtotal_incl_vat=ZERO_EUR,
        )

    if dtype == DiscountType.PERCENTAGE:
        raw_discount = quantize_eur(merchandise_subtotal * (dvalue_q / HUNDRED))
    else:
        raw_discount = dvalue_q

    if cap_q is not None and raw_discount > cap_q:
        raw_discount = cap_q

    discount_amount = min(raw_discount, merchandise_subtotal)
    line_allocations = allocate_proportional_discount(normalized_lines, discount_amount)
    discounted_subtotal = quantize_eur(merchandise_subtotal - discount_amount)

    return PromotionCalculationResult(
        merchandise_subtotal_incl_vat=merchandise_subtotal,
        discount_amount=discount_amount,
        line_allocations=line_allocations,
        discounted_subtotal_incl_vat=discounted_subtotal,
    )


def evaluate_promotion_eligibility(
    *,
    promo: PromotionModel | None,
    requested_code: str,
    line_merchandise_grosses: Sequence[Decimal],
    customer_redemptions: int,
    now: datetime,
) -> PromotionEligibilityEvaluation:
    """Evaluate promo rules against merchandise grosses (DRS & delivery excluded)."""
    normalized_code = normalize_promo_code(requested_code)
    normalized_lines = [quantize_eur(to_decimal(line)) for line in line_merchandise_grosses]
    merchandise_subtotal = quantize_eur(sum(normalized_lines, ZERO_EUR))
    zero_allocations = [ZERO_EUR for _ in normalized_lines]
    now_utc = _ensure_utc(now)

    def _ineligible(
        reason_code: str,
        message: str,
        resolved_promo: PromotionModel | None = None,
    ) -> PromotionEligibilityEvaluation:
        return PromotionEligibilityEvaluation(
            eligible=False,
            code=resolved_promo.code if resolved_promo is not None else normalized_code,
            reason_code=reason_code,
            message=message,
            discount_type=(
                DiscountType(resolved_promo.discount_type) if resolved_promo is not None else None
            ),
            discount_value=(resolved_promo.discount_value if resolved_promo is not None else None),
            merchandise_subtotal_incl_vat=merchandise_subtotal,
            discount_amount=ZERO_EUR,
            line_allocations=zero_allocations,
            discounted_subtotal_incl_vat=merchandise_subtotal,
        )

    if promo is None:
        return _ineligible("PROMO_NOT_FOUND", "Promotion code was not found.")

    if not promo.is_active:
        return _ineligible("PROMO_INACTIVE", "Promotion code is not currently active.", promo)

    starts_at = _ensure_utc(promo.starts_at)
    ends_at = _ensure_utc(promo.ends_at)
    if now_utc < starts_at:
        return _ineligible("PROMO_NOT_STARTED", "Promotion code is not valid yet.", promo)
    if now_utc >= ends_at:
        return _ineligible("PROMO_EXPIRED", "Promotion code has expired.", promo)

    if promo.max_total_uses is not None and promo.current_uses >= promo.max_total_uses:
        return _ineligible(
            "PROMO_USAGE_LIMIT_REACHED",
            "Promotion code has reached its maximum total redemption limit.",
            promo,
        )

    if customer_redemptions >= promo.max_uses_per_customer:
        return _ineligible(
            "PROMO_CUSTOMER_LIMIT_REACHED",
            "You have already reached the maximum uses allowed for this promotion code.",
            promo,
        )

    if not normalized_lines or merchandise_subtotal <= ZERO_EUR:
        return _ineligible(
            "PROMO_EMPTY_BASKET",
            "Add eligible items to your cart before applying a promotion code.",
            promo,
        )

    min_order_eur = quantize_eur(promo.min_order_eur)
    if merchandise_subtotal < min_order_eur:
        return _ineligible(
            "PROMO_MIN_ORDER_NOT_MET",
            (
                f"Minimum merchandise spend of EUR {min_order_eur:.2f} "
                "(excluding DRS deposits and delivery fees) is required."
            ),
            promo,
        )

    calc = calculate_promotion_discount(
        discount_type=promo.discount_type,
        discount_value=promo.discount_value,
        line_merchandise_grosses=normalized_lines,
        max_discount_eur=promo.max_discount_eur,
    )
    return PromotionEligibilityEvaluation(
        eligible=True,
        code=promo.code,
        reason_code=None,
        message=None,
        discount_type=DiscountType(promo.discount_type),
        discount_value=promo.discount_value,
        merchandise_subtotal_incl_vat=calc.merchandise_subtotal_incl_vat,
        discount_amount=calc.discount_amount,
        line_allocations=calc.line_allocations,
        discounted_subtotal_incl_vat=calc.discounted_subtotal_incl_vat,
    )
