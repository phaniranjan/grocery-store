from decimal import Decimal

import pytest
from app.core.money import (
    allocate_proportional_discount,
    calculate_line_drs_deposit,
    extract_vat_bucket_level,
    extract_vat_from_gross,
    from_stripe_cents,
    quantize_eur,
    to_decimal,
    to_stripe_cents,
)

NON_FINITE_DECIMALS = [
    Decimal("NaN"),
    Decimal("sNaN"),
    Decimal("Infinity"),
    Decimal("-Infinity"),
]


@pytest.mark.unit
def test_to_decimal_rejects_float_inputs() -> None:
    with pytest.raises(TypeError, match="float"):
        to_decimal(12.99)  # type: ignore[arg-type]

    assert to_decimal("12.99") == Decimal("12.99")
    assert to_decimal(5) == Decimal("5")


@pytest.mark.unit
@pytest.mark.parametrize("bad_value", [*NON_FINITE_DECIMALS, "NaN", "Infinity", "-Infinity", "inf"])
def test_to_decimal_rejects_non_finite_values(bad_value: Decimal | str) -> None:
    with pytest.raises(ValueError, match="finite"):
        to_decimal(bad_value)


@pytest.mark.unit
@pytest.mark.parametrize("bad_decimal", NON_FINITE_DECIMALS)
def test_all_financial_functions_reject_non_finite_decimals(bad_decimal: Decimal) -> None:
    with pytest.raises(ValueError, match="finite"):
        quantize_eur(bad_decimal)

    with pytest.raises(ValueError, match="finite"):
        to_stripe_cents(bad_decimal)

    with pytest.raises(ValueError, match="finite"):
        extract_vat_from_gross(bad_decimal, Decimal("0.2300"))

    with pytest.raises(ValueError, match="finite"):
        extract_vat_from_gross(Decimal("10.00"), bad_decimal)

    if not bad_decimal.is_snan():
        with pytest.raises(ValueError, match="finite"):
            extract_vat_bucket_level({bad_decimal: [Decimal("10.00")]})

    with pytest.raises(ValueError, match="finite"):
        extract_vat_bucket_level({Decimal("0.2300"): [bad_decimal]})

    with pytest.raises(ValueError, match="finite"):
        calculate_line_drs_deposit(bad_decimal, Decimal("1"))

    with pytest.raises(ValueError, match="finite"):
        calculate_line_drs_deposit(Decimal("0.15"), bad_decimal)

    with pytest.raises(ValueError, match="finite"):
        allocate_proportional_discount([bad_decimal], Decimal("0.00"))

    with pytest.raises(ValueError, match="finite"):
        allocate_proportional_discount([Decimal("10.00")], bad_decimal)


@pytest.mark.unit
def test_quantize_eur_uses_round_half_up() -> None:
    assert quantize_eur(Decimal("1.005")) == Decimal("1.01")
    assert quantize_eur(Decimal("1.004")) == Decimal("1.00")


@pytest.mark.unit
def test_stripe_cents_round_trip() -> None:
    assert to_stripe_cents(Decimal("42.95")) == 4295
    assert from_stripe_cents(4295) == Decimal("42.95")

    with pytest.raises(ValueError, match="negative"):
        to_stripe_cents(Decimal("-0.01"))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("gross", "rate", "expected_net", "expected_vat"),
    [
        (Decimal("2.00"), Decimal("0.0000"), Decimal("2.00"), Decimal("0.00")),
        (Decimal("1.50"), Decimal("0.2300"), Decimal("1.22"), Decimal("0.28")),
        (Decimal("1.20"), Decimal("0.2300"), Decimal("0.98"), Decimal("0.22")),
        (Decimal("10.00"), Decimal("0.1350"), Decimal("8.81"), Decimal("1.19")),
        (Decimal("10.00"), Decimal("0.0900"), Decimal("9.17"), Decimal("0.83")),
    ],
)
def test_extract_vat_from_gross_with_configurable_rates(
    gross: Decimal,
    rate: Decimal,
    expected_net: Decimal,
    expected_vat: Decimal,
) -> None:
    breakdown = extract_vat_from_gross(gross, rate)

    assert breakdown.gross == gross
    assert breakdown.net == expected_net
    assert breakdown.vat == expected_vat
    assert breakdown.net + breakdown.vat == breakdown.gross


@pytest.mark.unit
def test_extract_vat_bucket_level_sums_by_rate_before_rounding() -> None:
    buckets = extract_vat_bucket_level(
        {
            Decimal("0.2300"): [Decimal("1.50"), Decimal("1.20")],
            Decimal("0.0000"): [Decimal("2.00")],
        }
    )

    assert buckets[Decimal("0.2300")].gross == Decimal("2.70")
    assert buckets[Decimal("0.2300")].net == Decimal("2.20")
    assert buckets[Decimal("0.2300")].vat == Decimal("0.50")
    assert buckets[Decimal("0.0000")].vat == Decimal("0.00")


@pytest.mark.unit
def test_calculate_line_drs_deposit_computes_extended_line_amount() -> None:
    assert calculate_line_drs_deposit(Decimal("0.15"), Decimal("6")) == Decimal("0.90")
    assert calculate_line_drs_deposit(Decimal("0.15"), Decimal("6.000")) == Decimal("0.90")
    assert calculate_line_drs_deposit(Decimal("0.25"), Decimal("2")) == Decimal("0.50")
    assert calculate_line_drs_deposit(Decimal("0.00"), Decimal("3")) == Decimal("0.00")

    with pytest.raises(ValueError, match="whole-unit integer"):
        calculate_line_drs_deposit(Decimal("0.15"), Decimal("1.005"))

    with pytest.raises(ValueError, match="whole-unit integer"):
        calculate_line_drs_deposit(Decimal("0.15"), Decimal("1.50"))

    with pytest.raises(ValueError, match="3 decimal places"):
        calculate_line_drs_deposit(Decimal("0.00"), Decimal("1.0005"))


@pytest.mark.unit
def test_allocate_proportional_discount_largest_remainder_zero_penny_drift() -> None:
    line_grosses = [Decimal("10.00"), Decimal("10.00"), Decimal("10.00")]
    allocated = allocate_proportional_discount(line_grosses, Decimal("1.00"))

    assert allocated == [Decimal("0.34"), Decimal("0.33"), Decimal("0.33")]
    assert sum(allocated) == Decimal("1.00")


@pytest.mark.unit
def test_allocate_proportional_discount_mixed_basket_and_caps() -> None:
    line_grosses = [Decimal("2.00"), Decimal("1.50"), Decimal("1.20")]
    allocated = allocate_proportional_discount(line_grosses, Decimal("1.00"))

    assert sum(allocated) == Decimal("1.00")
    for alloc, gross in zip(allocated, line_grosses, strict=True):
        assert Decimal("0.00") <= alloc <= gross

    with pytest.raises(ValueError, match="exceed"):
        allocate_proportional_discount([Decimal("5.00")], Decimal("5.01"))
