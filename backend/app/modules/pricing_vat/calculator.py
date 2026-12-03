from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from app.core.exceptions import TaxConfigurationUnconfirmedError, ValidationDomainError
from app.core.money import (
    ZERO_EUR,
    allocate_proportional_discount,
    calculate_line_drs_deposit,
    extract_vat_bucket_level,
    extract_vat_from_gross,
    from_stripe_cents,
    quantize_eur,
    to_stripe_cents,
)
from app.modules.catalogue.models import PricingUnit
from app.modules.pricing_vat.models import DeliveryVatMode, StoreSettingsModel, VatRoundingMode

_MAX_ORDERED_QTY = Decimal("9999999.999")
_KG_QTY_SCALE = Decimal("0.001")
_UNIT_QTY_SCALE = Decimal("1")


@dataclass(frozen=True, slots=True)
class PricableLineInput:
    """Line item inputs using DB-configured retail gross prices, deposits, and VAT rates."""

    product_id: UUID
    ordered_qty: Decimal
    unit_price_incl_vat: Decimal
    deposit_amount_eur: Decimal
    tax_category_code: str
    vat_rate: Decimal
    pricing_unit: PricingUnit = PricingUnit.UNIT


@dataclass(frozen=True, slots=True)
class VatRateBucketSummary:
    """Extracted net and VAT totals aggregated by configured VAT rate."""

    vat_rate: Decimal
    merchandise_gross_incl_vat: Decimal
    merchandise_net_excl_vat: Decimal
    merchandise_vat_amount: Decimal


@dataclass(frozen=True, slots=True)
class PricedLineBreakdown:
    """Authoritative line-level EUR pricing, VAT extraction, and DRS deposit breakdown."""

    product_id: UUID
    ordered_qty: Decimal
    unit_price_incl_vat: Decimal
    merchandise_gross_incl_vat: Decimal
    discount_allocated: Decimal
    discounted_merchandise_incl_vat: Decimal
    net_amount: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    unit_deposit_eur: Decimal
    deposit_amount: Decimal
    line_total: Decimal


@dataclass(frozen=True, slots=True)
class BasketPriceBreakdown:
    """Complete basket pricing output including VAT buckets, DRS deposits, and delivery VAT."""

    lines: tuple[PricedLineBreakdown, ...]
    vat_buckets: tuple[VatRateBucketSummary, ...]
    subtotal_incl_vat: Decimal
    discount_amount: Decimal
    deposit_total: Decimal
    delivery_fee_incl_vat: Decimal
    delivery_fee_vat: Decimal
    vat_total: Decimal
    total_amount: Decimal
    vat_rounding_mode: VatRoundingMode
    delivery_vat_mode: DeliveryVatMode


def ensure_tax_configuration_confirmed(
    settings: StoreSettingsModel | None,
) -> tuple[VatRoundingMode, DeliveryVatMode]:
    """Fail closed until store VAT rounding and delivery VAT modes are formally confirmed."""
    if (
        settings is None
        or not settings.tax_config_confirmed
        or settings.vat_rounding_mode is None
        or settings.delivery_vat_mode is None
    ):
        raise TaxConfigurationUnconfirmedError(
            "Store VAT rounding and delivery VAT rules must be confirmed "
            "before pricing or checkout."
        )
    return (
        VatRoundingMode(settings.vat_rounding_mode),
        DeliveryVatMode(settings.delivery_vat_mode),
    )


def _apportion_bucket_vat(
    discounted_grosses: Sequence[Decimal],
    bucket_rate: Decimal,
    bucket_vat_total: Decimal,
) -> list[Decimal]:
    """Distribute exact bucket-level VAT across bucket lines with zero penny drift."""
    bucket_vat_cents = to_stripe_cents(bucket_vat_total)
    if bucket_vat_cents == 0 or not discounted_grosses or bucket_rate == Decimal("0"):
        return [ZERO_EUR for _ in discounted_grosses]

    line_vats_cents_exact = [
        (gross - (gross / (Decimal("1") + bucket_rate))) * Decimal("100")
        for gross in discounted_grosses
    ]
    base_cents = [int(exact // Decimal("1")) for exact in line_vats_cents_exact]
    remainders = [
        exact - Decimal(base) for exact, base in zip(line_vats_cents_exact, base_cents, strict=True)
    ]

    gross_cents = [to_stripe_cents(gross) for gross in discounted_grosses]
    diff = bucket_vat_cents - sum(base_cents)
    if diff > 0:
        ranked = sorted(
            range(len(discounted_grosses)),
            key=lambda i: (-remainders[i], i),
        )
        for idx in ranked:
            if diff == 0:
                break
            if base_cents[idx] < gross_cents[idx]:
                base_cents[idx] += 1
                diff -= 1
    elif diff < 0:
        ranked_down = sorted(
            range(len(discounted_grosses)),
            key=lambda i: (remainders[i], -i),
        )
        for idx in ranked_down:
            if diff == 0:
                break
            if base_cents[idx] > 0:
                base_cents[idx] -= 1
                diff += 1

    return [from_stripe_cents(cents) for cents in base_cents]


def _allocate_weighted_eur(weights: Sequence[Decimal], target_eur: Decimal) -> list[Decimal]:
    """Apportion target EUR proportionally across non-negative weights via largest remainder."""
    target_cents = to_stripe_cents(target_eur)
    weight_cents = [to_stripe_cents(w) for w in weights]
    total_weight = sum(weight_cents)
    if target_cents == 0 or total_weight == 0:
        return [ZERO_EUR for _ in weights]

    numerators = [target_cents * w for w in weight_cents]
    base_cents = [num // total_weight for num in numerators]
    remainders = [num % total_weight for num in numerators]
    leftover = target_cents - sum(base_cents)
    ranked = sorted(range(len(weights)), key=lambda idx: (-remainders[idx], idx))
    for idx in ranked[:leftover]:
        base_cents[idx] += 1
    return [from_stripe_cents(cents) for cents in base_cents]


def validate_line_quantity(
    ordered_qty: Decimal,
    pricing_unit: PricingUnit,
    deposit_amount_eur: Decimal,
) -> Decimal:
    """Enforce UNIT/KG scale and precision rules without silently rounding invalid values."""
    if not ordered_qty.is_finite():
        raise ValidationDomainError(
            "Ordered quantity must be a finite Decimal.",
            code="INVALID_QUANTITY",
        )
    if ordered_qty <= Decimal("0"):
        raise ValidationDomainError(
            "Ordered quantity must be greater than zero.",
            code="INVALID_QUANTITY",
        )
    if ordered_qty > _MAX_ORDERED_QTY or ordered_qty != ordered_qty.quantize(_KG_QTY_SCALE):
        raise ValidationDomainError(
            "Ordered quantity exceeds Numeric(10, 3) precision or scale limits.",
            code="INVALID_QUANTITY",
        )
    if pricing_unit == PricingUnit.UNIT and ordered_qty != ordered_qty.quantize(_UNIT_QTY_SCALE):
        raise ValidationDomainError(
            "UNIT-priced products require whole-number quantities.",
            code="INVALID_QUANTITY",
        )
    if deposit_amount_eur > ZERO_EUR and pricing_unit != PricingUnit.UNIT:
        raise ValidationDomainError(
            "Per-unit DRS deposits are only permitted on UNIT-priced products.",
            code="INVALID_DRS_QUANTITY",
        )
    return ordered_qty.quantize(_KG_QTY_SCALE)


_validate_line_quantity = validate_line_quantity


def calculate_basket_pricing(
    lines: Sequence[PricableLineInput],
    *,
    discount_amount: Decimal = ZERO_EUR,
    delivery_fee_incl_vat: Decimal = ZERO_EUR,
    vat_rounding_mode: VatRoundingMode,
    delivery_vat_mode: DeliveryVatMode,
    standard_23_rate: Decimal | None = None,
) -> BasketPriceBreakdown:
    """Compute exact Decimal line/bucket VAT, 0%-VAT DRS deposits, and delivery VAT."""
    if delivery_vat_mode == DeliveryVatMode.STANDARD_23 and standard_23_rate is None:
        raise ValidationDomainError(
            "Active tax category 'STANDARD_23' is required when delivery_vat_mode is STANDARD_23.",
            code="STANDARD_TAX_CATEGORY_MISSING",
        )

    try:
        quantized_discount = quantize_eur(discount_amount)
        quantized_delivery_fee = quantize_eur(delivery_fee_incl_vat)
    except ValueError as exc:
        raise ValidationDomainError(str(exc), code="INVALID_MONETARY_AMOUNT") from exc

    if quantized_discount < ZERO_EUR or quantized_delivery_fee < ZERO_EUR:
        raise ValidationDomainError(
            "Discount amount and delivery fee must be non-negative.",
            code="INVALID_MONETARY_AMOUNT",
        )

    raw_grosses: list[Decimal] = []
    line_deposits: list[Decimal] = []
    for line in lines:
        if (
            not line.ordered_qty.is_finite()
            or not line.unit_price_incl_vat.is_finite()
            or not line.deposit_amount_eur.is_finite()
            or not line.vat_rate.is_finite()
        ):
            raise ValidationDomainError(
                "Line pricing inputs must be finite Decimals.",
                code="INVALID_MONETARY_AMOUNT",
            )
        if line.unit_price_incl_vat < ZERO_EUR or line.deposit_amount_eur < ZERO_EUR:
            raise ValidationDomainError(
                "Unit price and DRS deposit must be non-negative.",
                code="INVALID_MONETARY_AMOUNT",
            )
        _validate_line_quantity(
            line.ordered_qty,
            line.pricing_unit,
            line.deposit_amount_eur,
        )
        if line.vat_rate < Decimal("0") or line.vat_rate > Decimal("1"):
            raise ValidationDomainError(
                "VAT rate must be between 0 and 1.",
                code="INVALID_VAT_RATE",
            )

        raw_grosses.append(quantize_eur(line.unit_price_incl_vat * line.ordered_qty))
        line_deposits.append(calculate_line_drs_deposit(line.deposit_amount_eur, line.ordered_qty))

    try:
        allocated_discounts = allocate_proportional_discount(raw_grosses, quantized_discount)
    except ValueError as exc:
        raise ValidationDomainError(str(exc), code="INVALID_DISCOUNT_AMOUNT") from exc

    discounted_grosses = [
        gross - disc for gross, disc in zip(raw_grosses, allocated_discounts, strict=True)
    ]

    line_vats: list[Decimal] = [ZERO_EUR] * len(lines)
    vat_buckets: list[VatRateBucketSummary] = []

    if vat_rounding_mode == VatRoundingMode.LINE_LEVEL:
        bucket_grosses: dict[Decimal, Decimal] = defaultdict(lambda: ZERO_EUR)
        bucket_nets: dict[Decimal, Decimal] = defaultdict(lambda: ZERO_EUR)
        bucket_vats: dict[Decimal, Decimal] = defaultdict(lambda: ZERO_EUR)
        for idx, line in enumerate(lines):
            vb = extract_vat_from_gross(discounted_grosses[idx], line.vat_rate)
            line_vats[idx] = vb.vat
            bucket_grosses[line.vat_rate] += vb.gross
            bucket_nets[line.vat_rate] += vb.net
            bucket_vats[line.vat_rate] += vb.vat
        for rate in sorted(bucket_grosses):
            vat_buckets.append(
                VatRateBucketSummary(
                    vat_rate=rate,
                    merchandise_gross_incl_vat=bucket_grosses[rate],
                    merchandise_net_excl_vat=bucket_nets[rate],
                    merchandise_vat_amount=bucket_vats[rate],
                )
            )
    else:
        grouped_indices: dict[Decimal, list[int]] = defaultdict(list)
        grouped_grosses: dict[Decimal, list[Decimal]] = defaultdict(list)
        for idx, line in enumerate(lines):
            grouped_indices[line.vat_rate].append(idx)
            grouped_grosses[line.vat_rate].append(discounted_grosses[idx])

        extracted_buckets = extract_vat_bucket_level(grouped_grosses)
        for rate in sorted(extracted_buckets):
            bucket_vb = extracted_buckets[rate]
            vat_buckets.append(
                VatRateBucketSummary(
                    vat_rate=rate,
                    merchandise_gross_incl_vat=bucket_vb.gross,
                    merchandise_net_excl_vat=bucket_vb.net,
                    merchandise_vat_amount=bucket_vb.vat,
                )
            )
            apportioned = _apportion_bucket_vat(grouped_grosses[rate], rate, bucket_vb.vat)
            for idx, line_vat in zip(grouped_indices[rate], apportioned, strict=True):
                line_vats[idx] = line_vat

    priced_lines: list[PricedLineBreakdown] = []
    for idx, line in enumerate(lines):
        discounted = discounted_grosses[idx]
        vat_amt = line_vats[idx]
        net_amt = discounted - vat_amt
        deposit_amt = line_deposits[idx]
        priced_lines.append(
            PricedLineBreakdown(
                product_id=line.product_id,
                ordered_qty=line.ordered_qty,
                unit_price_incl_vat=quantize_eur(line.unit_price_incl_vat),
                merchandise_gross_incl_vat=raw_grosses[idx],
                discount_allocated=allocated_discounts[idx],
                discounted_merchandise_incl_vat=discounted,
                net_amount=net_amt,
                vat_rate=line.vat_rate,
                vat_amount=vat_amt,
                unit_deposit_eur=quantize_eur(line.deposit_amount_eur),
                deposit_amount=deposit_amt,
                line_total=discounted + deposit_amt,
            )
        )

    delivery_fee_vat = ZERO_EUR
    if quantized_delivery_fee > ZERO_EUR:
        if delivery_vat_mode == DeliveryVatMode.ZERO_OR_EXEMPT:
            delivery_fee_vat = ZERO_EUR
        elif delivery_vat_mode == DeliveryVatMode.STANDARD_23:
            assert standard_23_rate is not None
            delivery_fee_vat = extract_vat_from_gross(quantized_delivery_fee, standard_23_rate).vat
        else:
            # PROPORTIONAL delivery VAT across non-DRS merchandise VAT buckets
            bucket_rates = [bucket.vat_rate for bucket in vat_buckets]
            bucket_weights = [bucket.merchandise_gross_incl_vat for bucket in vat_buckets]
            if (
                sum(bucket_weights, start=ZERO_EUR) == ZERO_EUR
                and sum(raw_grosses, start=ZERO_EUR) > ZERO_EUR
            ):
                pre_discount_by_rate: dict[Decimal, Decimal] = defaultdict(lambda: ZERO_EUR)
                for line, raw_gross in zip(lines, raw_grosses, strict=True):
                    pre_discount_by_rate[line.vat_rate] += raw_gross
                bucket_rates = sorted(pre_discount_by_rate)
                bucket_weights = [pre_discount_by_rate[rate] for rate in bucket_rates]

            if sum(bucket_weights, start=ZERO_EUR) > ZERO_EUR:
                fee_slices = _allocate_weighted_eur(bucket_weights, quantized_delivery_fee)
                delivery_fee_vat = sum(
                    (
                        extract_vat_from_gross(slice_gross, rate).vat
                        for slice_gross, rate in zip(fee_slices, bucket_rates, strict=True)
                    ),
                    start=ZERO_EUR,
                )

    subtotal_incl_vat = sum(raw_grosses, start=ZERO_EUR)
    actual_discount = sum(allocated_discounts, start=ZERO_EUR)
    deposit_total = sum(line_deposits, start=ZERO_EUR)
    merchandise_vat_total = sum(line_vats, start=ZERO_EUR)
    vat_total = merchandise_vat_total + delivery_fee_vat
    total_amount = (subtotal_incl_vat - actual_discount) + deposit_total + quantized_delivery_fee

    return BasketPriceBreakdown(
        lines=tuple(priced_lines),
        vat_buckets=tuple(vat_buckets),
        subtotal_incl_vat=subtotal_incl_vat,
        discount_amount=actual_discount,
        deposit_total=deposit_total,
        delivery_fee_incl_vat=quantized_delivery_fee,
        delivery_fee_vat=delivery_fee_vat,
        vat_total=vat_total,
        total_amount=total_amount,
        vat_rounding_mode=vat_rounding_mode,
        delivery_vat_mode=delivery_vat_mode,
    )
