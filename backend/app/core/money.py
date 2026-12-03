from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

EUR_QUANT = Decimal("0.01")
ZERO_EUR = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class VatBreakdown:
    """Exact EUR breakdown extracted from a VAT-inclusive gross amount."""

    gross: Decimal
    net: Decimal
    vat: Decimal


def _require_finite(value: Decimal, *, label: str = "Decimal value") -> Decimal:
    """Reject NaN, sNaN, Infinity, and -Infinity."""
    if not value.is_finite():
        raise ValueError(f"{label} must be a finite Decimal.")
    return value


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert numeric input to a finite Decimal while forbidding binary floats."""
    if isinstance(value, float):
        raise TypeError("Binary float values are forbidden for monetary or tax calculations.")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Input cannot be parsed as a valid finite Decimal.") from exc
    return _require_finite(dec)


def quantize_eur(amount: Decimal) -> Decimal:
    """Round a finite EUR Decimal amount to 2 decimal places using ROUND_HALF_UP."""
    _require_finite(amount, label="Monetary amount")
    return amount.quantize(EUR_QUANT, rounding=ROUND_HALF_UP)


def to_stripe_cents(amount: Decimal) -> int:
    """Convert a finite non-negative EUR Decimal amount to integer minor units (cents)."""
    _require_finite(amount, label="Monetary amount")
    if amount < ZERO_EUR:
        raise ValueError("Monetary amount cannot be negative when converting to cents.")
    quantized = quantize_eur(amount)
    return int((quantized * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_stripe_cents(cents: int) -> Decimal:
    """Convert Stripe integer minor units (cents) to an EUR Decimal."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise TypeError("Minor-unit cents must be an integer.")
    if cents < 0:
        raise ValueError("Minor-unit cents cannot be negative.")
    return quantize_eur(Decimal(cents) / Decimal("100"))


def extract_vat_from_gross(gross_incl_vat: Decimal, vat_rate: Decimal) -> VatBreakdown:
    """Backwards-extract net and VAT from a finite VAT-inclusive EUR amount."""
    _require_finite(gross_incl_vat, label="Gross amount")
    _require_finite(vat_rate, label="VAT rate")
    if gross_incl_vat < ZERO_EUR:
        raise ValueError("Gross amount cannot be negative.")
    if vat_rate < Decimal("0") or vat_rate > Decimal("1"):
        raise ValueError("VAT rate must be between 0 and 1.")

    gross = quantize_eur(gross_incl_vat)
    net = quantize_eur(gross / (Decimal("1") + vat_rate))
    vat = gross - net
    return VatBreakdown(gross=gross, net=net, vat=vat)


def extract_vat_bucket_level(
    line_grosses_by_rate: Mapping[Decimal, Sequence[Decimal]],
) -> dict[Decimal, VatBreakdown]:
    """Sum gross amounts per configured VAT rate before backwards VAT extraction."""
    result: dict[Decimal, VatBreakdown] = {}
    for rate, grosses in line_grosses_by_rate.items():
        _require_finite(rate, label="VAT rate")
        validated_grosses = [_require_finite(g, label="Line gross amount") for g in grosses]
        bucket_gross = quantize_eur(sum(validated_grosses, start=ZERO_EUR))
        result[rate] = extract_vat_from_gross(bucket_gross, rate)
    return result


def calculate_line_drs_deposit(unit_deposit_eur: Decimal, ordered_qty: Decimal) -> Decimal:
    """Calculate the extended 0%-VAT DRS line deposit from per-unit deposit * quantity."""
    _require_finite(unit_deposit_eur, label="Unit deposit amount")
    _require_finite(ordered_qty, label="Ordered quantity")
    if unit_deposit_eur < ZERO_EUR or ordered_qty < Decimal("0"):
        raise ValueError("Deposit amount and ordered quantity must be non-negative.")
    if ordered_qty != ordered_qty.quantize(Decimal("0.001")):
        raise ValueError("Ordered quantity cannot exceed 3 decimal places.")
    if unit_deposit_eur > ZERO_EUR and ordered_qty != ordered_qty.quantize(Decimal("1")):
        raise ValueError("DRS deposit requires a whole-unit integer ordered quantity.")
    return quantize_eur(unit_deposit_eur * ordered_qty)


def allocate_proportional_discount(
    line_grosses: Sequence[Decimal],
    total_discount: Decimal,
) -> list[Decimal]:
    """Apportion an order-level discount across lines using largest-remainder penny allocation."""
    _require_finite(total_discount, label="Total discount")
    validated_grosses = [_require_finite(g, label="Line gross amount") for g in line_grosses]

    if not validated_grosses:
        if quantize_eur(total_discount) != ZERO_EUR:
            raise ValueError("Cannot allocate a non-zero discount across zero lines.")
        return []

    if total_discount < ZERO_EUR:
        raise ValueError("Total discount cannot be negative.")

    gross_cents = [to_stripe_cents(g) for g in validated_grosses]
    total_gross_cents = sum(gross_cents)
    discount_cents = to_stripe_cents(total_discount)

    if discount_cents > total_gross_cents:
        raise ValueError("Total discount cannot exceed total merchandise gross amount.")

    if discount_cents == 0 or total_gross_cents == 0:
        return [ZERO_EUR for _ in validated_grosses]

    exact_numerators = [discount_cents * g_cents for g_cents in gross_cents]
    base_cents = [num // total_gross_cents for num in exact_numerators]
    remainders = [num % total_gross_cents for num in exact_numerators]

    leftover_cents = discount_cents - sum(base_cents)
    ranked_indices = sorted(
        range(len(validated_grosses)),
        key=lambda idx: (-remainders[idx], idx),
    )

    for idx in ranked_indices:
        if leftover_cents == 0:
            break
        if base_cents[idx] < gross_cents[idx]:
            base_cents[idx] += 1
            leftover_cents -= 1

    return [from_stripe_cents(cents) for cents in base_cents]
