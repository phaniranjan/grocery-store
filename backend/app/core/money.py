from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

EUR_QUANT = Decimal("0.01")
ZERO_EUR = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class VatBreakdown:
    """Exact EUR breakdown extracted from a VAT-inclusive gross amount."""

    gross: Decimal
    net: Decimal
    vat: Decimal


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert numeric input to Decimal while strictly forbidding binary floats."""
    if isinstance(value, float):
        raise TypeError("Binary float values are forbidden for monetary or tax calculations.")
    return value if isinstance(value, Decimal) else Decimal(value)


def quantize_eur(amount: Decimal) -> Decimal:
    """Round an EUR Decimal amount to 2 decimal places using ROUND_HALF_UP."""
    return amount.quantize(EUR_QUANT, rounding=ROUND_HALF_UP)


def to_stripe_cents(amount: Decimal) -> int:
    """Convert a non-negative EUR Decimal amount to integer minor units (cents)."""
    if amount < ZERO_EUR:
        raise ValueError("Monetary amount cannot be negative when converting to cents.")
    quantized = quantize_eur(amount)
    return int((quantized * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_stripe_cents(cents: int) -> Decimal:
    """Convert Stripe integer minor units (cents) to an EUR Decimal."""
    if cents < 0:
        raise ValueError("Minor-unit cents cannot be negative.")
    return quantize_eur(Decimal(cents) / Decimal("100"))


def extract_vat_from_gross(gross_incl_vat: Decimal, vat_rate: Decimal) -> VatBreakdown:
    """Backwards-extract net and VAT from a VAT-inclusive EUR amount."""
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
        bucket_gross = quantize_eur(sum(grosses, start=ZERO_EUR))
        result[rate] = extract_vat_from_gross(bucket_gross, rate)
    return result


def calculate_line_drs_deposit(unit_deposit_eur: Decimal, ordered_qty: Decimal) -> Decimal:
    """Calculate the extended 0%-VAT DRS line deposit from per-unit deposit * quantity."""
    if unit_deposit_eur < ZERO_EUR or ordered_qty < Decimal("0"):
        raise ValueError("Deposit amount and ordered quantity must be non-negative.")
    return quantize_eur(unit_deposit_eur * ordered_qty)


def allocate_proportional_discount(
    line_grosses: Sequence[Decimal],
    total_discount: Decimal,
) -> list[Decimal]:
    """Apportion an order-level discount across lines using largest-remainder penny allocation."""
    if not line_grosses:
        if quantize_eur(total_discount) != ZERO_EUR:
            raise ValueError("Cannot allocate a non-zero discount across zero lines.")
        return []

    if total_discount < ZERO_EUR:
        raise ValueError("Total discount cannot be negative.")

    gross_cents = [to_stripe_cents(g) for g in line_grosses]
    total_gross_cents = sum(gross_cents)
    discount_cents = to_stripe_cents(total_discount)

    if discount_cents > total_gross_cents:
        raise ValueError("Total discount cannot exceed total merchandise gross amount.")

    if discount_cents == 0 or total_gross_cents == 0:
        return [ZERO_EUR for _ in line_grosses]

    exact_numerators = [discount_cents * g_cents for g_cents in gross_cents]
    base_cents = [num // total_gross_cents for num in exact_numerators]
    remainders = [num % total_gross_cents for num in exact_numerators]

    leftover_cents = discount_cents - sum(base_cents)
    ranked_indices = sorted(
        range(len(line_grosses)),
        key=lambda idx: (-remainders[idx], idx),
    )

    for idx in ranked_indices:
        if leftover_cents == 0:
            break
        if base_cents[idx] < gross_cents[idx]:
            base_cents[idx] += 1
            leftover_cents -= 1

    return [from_stripe_cents(cents) for cents in base_cents]
