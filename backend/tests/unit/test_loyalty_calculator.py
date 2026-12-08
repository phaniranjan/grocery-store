from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from app.core.exceptions import ValidationDomainError
from app.modules.catalogue.models import PricingUnit
from app.modules.loyalty.calculator import (
    calculate_earned_points,
    calculate_incremental_earn_reversal,
    calculate_loyalty_redemption_quote,
    calculate_order_qualifying_merchandise,
)
from app.modules.loyalty.models import LoyaltyConfigModel
from app.modules.orders.models import (
    OrderItemModel,
    OrderModel,
    OrderStatus,
    PickStatus,
    SubstitutionRecordModel,
)


def _config(
    *,
    is_enabled: bool = True,
    earn_points_per_eur: str = "1.00",
    redeem_points_per_eur: int = 100,
    min_redeem_points: int = 100,
    max_redeem_pct: int = 50,
) -> LoyaltyConfigModel:
    return LoyaltyConfigModel(
        id=1,
        is_enabled=is_enabled,
        earn_points_per_eur=Decimal(earn_points_per_eur),
        redeem_points_per_eur=redeem_points_per_eur,
        min_redeem_points=min_redeem_points,
        max_redeem_pct_of_merchandise=max_redeem_pct,
        updated_at=datetime(2026, 12, 8, 12, 0, tzinfo=UTC),
    )


def _order(
    *,
    subtotal: str = "100.00",
    discount: str = "10.00",
    loyalty_discount: str = "0.00",
    loyalty_points_redeemed: int = 0,
    deposit: str = "2.00",
    delivery: str = "4.00",
) -> OrderModel:
    sub = Decimal(subtotal)
    disc = Decimal(discount)
    loy = Decimal(loyalty_discount)
    dep = Decimal(deposit)
    deliv = Decimal(delivery)
    return OrderModel(
        id=uuid4(),
        order_number="ORD-20261208-LOY001",
        customer_id=uuid4(),
        slot_id=uuid4(),
        fulfilment_type="DELIVERY",
        status=OrderStatus.DELIVERED.value,
        subtotal_incl_vat=sub,
        discount_amount=disc,
        loyalty_points_redeemed=loyalty_points_redeemed,
        loyalty_discount_amount=loy,
        delivery_fee_incl_vat=deliv,
        delivery_fee_vat=Decimal("0.00"),
        deposit_total=dep,
        vat_total=Decimal("0.00"),
        total_amount=(sub - disc - loy + dep + deliv),
    )


def test_qualifying_earn_base_excludes_promos_loyalty_drs_and_delivery() -> None:
    order = _order(
        subtotal="100.00",
        discount="10.00",
        loyalty_discount="0.00",
        deposit="2.00",
        delivery="4.00",
    )
    items = [
        OrderItemModel(
            id=uuid4(),
            order_id=order.id,
            product_id=uuid4(),
            product_name_snapshot="Sparkling Water Case",
            sku_snapshot="SKU-WAT",
            tax_category_code_snapshot="STANDARD_23",
            pricing_unit=PricingUnit.UNIT.value,
            ordered_qty=Decimal("10.000"),
            picked_qty=Decimal("10.000"),
            unit_price_incl_vat=Decimal("10.00"),
            discount_allocated=Decimal("10.00"),
            vat_rate=Decimal("0.2300"),
            vat_amount=Decimal("16.83"),
            deposit_amount=Decimal("2.00"),
            line_total=Decimal("92.00"),
            pick_status=PickStatus.PICKED.value,
        )
    ]

    qualifying = calculate_order_qualifying_merchandise(
        order=order,
        items=items,
        substitutions=[],
    )
    assert qualifying == Decimal("90.00")
    assert calculate_earned_points(qualifying, Decimal("1.00")) == 90

    # When EUR 5.00 (500 pts) was redeemed on the same order, earn base drops to EUR 85.00
    redeemed_order = _order(
        subtotal="100.00",
        discount="10.00",
        loyalty_discount="5.00",
        loyalty_points_redeemed=500,
        deposit="2.00",
        delivery="4.00",
    )
    redeemed_item = OrderItemModel(
        id=uuid4(),
        order_id=redeemed_order.id,
        product_id=uuid4(),
        product_name_snapshot="Sparkling Water Case",
        sku_snapshot="SKU-WAT",
        tax_category_code_snapshot="STANDARD_23",
        pricing_unit=PricingUnit.UNIT.value,
        ordered_qty=Decimal("10.000"),
        picked_qty=Decimal("10.000"),
        unit_price_incl_vat=Decimal("10.00"),
        discount_allocated=Decimal("15.00"),
        vat_rate=Decimal("0.2300"),
        vat_amount=Decimal("15.89"),
        deposit_amount=Decimal("2.00"),
        line_total=Decimal("87.00"),
        pick_status=PickStatus.PICKED.value,
    )
    redeemed_qualifying = calculate_order_qualifying_merchandise(
        order=redeemed_order,
        items=[redeemed_item],
        substitutions=[],
    )
    assert redeemed_qualifying == Decimal("85.00")
    assert calculate_earned_points(redeemed_qualifying, Decimal("1.00")) == 85


def test_qualifying_earn_base_excludes_short_picks_oos_and_substitution_refund_deltas() -> None:
    order = _order(subtotal="50.00", discount="0.00", deposit="1.50", delivery="4.00")
    item_oos = OrderItemModel(
        id=uuid4(),
        order_id=order.id,
        product_id=uuid4(),
        product_name_snapshot="Out of stock eggs",
        sku_snapshot="SKU-EGG",
        tax_category_code_snapshot="ZERO",
        pricing_unit=PricingUnit.UNIT.value,
        ordered_qty=Decimal("1.000"),
        picked_qty=Decimal("0.000"),
        unit_price_incl_vat=Decimal("10.00"),
        discount_allocated=Decimal("0.00"),
        vat_rate=Decimal("0.0000"),
        vat_amount=Decimal("0.00"),
        deposit_amount=Decimal("0.00"),
        line_total=Decimal("10.00"),
        pick_status=PickStatus.OUT_OF_STOCK.value,
    )
    item_partial = OrderItemModel(
        id=uuid4(),
        order_id=order.id,
        product_id=uuid4(),
        product_name_snapshot="Cola Cans",
        sku_snapshot="SKU-COL",
        tax_category_code_snapshot="STANDARD_23",
        pricing_unit=PricingUnit.UNIT.value,
        ordered_qty=Decimal("2.000"),
        picked_qty=Decimal("1.000"),
        unit_price_incl_vat=Decimal("10.00"),
        discount_allocated=Decimal("0.00"),
        vat_rate=Decimal("0.2300"),
        vat_amount=Decimal("3.74"),
        deposit_amount=Decimal("1.50"),
        line_total=Decimal("21.50"),
        pick_status=PickStatus.PICKED.value,
    )
    item_sub = OrderItemModel(
        id=uuid4(),
        order_id=order.id,
        product_id=uuid4(),
        product_name_snapshot="Olive Oil",
        sku_snapshot="SKU-OIL",
        tax_category_code_snapshot="ZERO",
        pricing_unit=PricingUnit.UNIT.value,
        ordered_qty=Decimal("1.000"),
        picked_qty=Decimal("1.000"),
        unit_price_incl_vat=Decimal("20.00"),
        discount_allocated=Decimal("0.00"),
        vat_rate=Decimal("0.0000"),
        vat_amount=Decimal("0.00"),
        deposit_amount=Decimal("0.00"),
        line_total=Decimal("20.00"),
        pick_status=PickStatus.SUBSTITUTED.value,
    )
    sub = SubstitutionRecordModel(
        id=uuid4(),
        order_item_id=item_sub.id,
        original_product_id=item_sub.product_id,
        substitute_product_id=uuid4(),
        substitute_name_snapshot="Smaller Olive Oil",
        original_unit_price=Decimal("20.00"),
        substitute_unit_price=Decimal("15.00"),
        refund_delta_eur=Decimal("5.00"),
        picker_user_id=uuid4(),
    )

    qualifying = calculate_order_qualifying_merchandise(
        order=order,
        items=[item_oos, item_partial, item_sub],
        substitutions=[sub],
    )
    # 0.00 (OOS) + 10.00 (1 of 2 cola excl DRS) + 15.00 (sub retained) = 25.00 EUR
    assert qualifying == Decimal("25.00")


def test_redemption_quote_validation_and_limits() -> None:
    cfg = _config(
        is_enabled=True, redeem_points_per_eur=100, min_redeem_points=100, max_redeem_pct=50
    )

    quote = calculate_loyalty_redemption_quote(
        config=cfg,
        account_balance=1200,
        requested_points=500,
        merchandise_after_promo_eur=Decimal("20.00"),
        delivery_and_drs_eur=Decimal("4.15"),
    )
    assert quote.points_to_redeem == 500
    assert quote.loyalty_discount_eur == Decimal("5.00")
    assert quote.max_redeemable_points_for_order == 1000
    assert quote.max_redeemable_eur_for_order == Decimal("10.00")

    with pytest.raises(ValidationDomainError, match="disabled"):
        calculate_loyalty_redemption_quote(
            config=_config(is_enabled=False),
            account_balance=500,
            requested_points=100,
            merchandise_after_promo_eur=Decimal("20.00"),
        )

    with pytest.raises(ValidationDomainError, match="available balance"):
        calculate_loyalty_redemption_quote(
            config=cfg,
            account_balance=-50,
            requested_points=100,
            merchandise_after_promo_eur=Decimal("20.00"),
        )

    with pytest.raises(ValidationDomainError, match="exceeds the maximum"):
        calculate_loyalty_redemption_quote(
            config=cfg,
            account_balance=2000,
            requested_points=1500,
            merchandise_after_promo_eur=Decimal("20.00"),
        )

    with pytest.raises(ValidationDomainError, match=r"EUR 0\.50"):
        calculate_loyalty_redemption_quote(
            config=_config(max_redeem_pct=100),
            account_balance=2000,
            requested_points=975,
            merchandise_after_promo_eur=Decimal("10.00"),
            delivery_and_drs_eur=Decimal("0.00"),
        )


def test_incremental_earn_reversal_across_partial_and_full_refunds() -> None:
    # Order earned 90 pts on EUR 90.00 qualifying merchandise (net paid EUR 96.00)
    pts_1, merch_1 = calculate_incremental_earn_reversal(
        earned_points=90,
        qualifying_order_merchandise_eur=Decimal("90.00"),
        net_paid_at_completion_eur=Decimal("96.00"),
        already_reversed_points=0,
        cumulative_non_picking_refunds_eur=Decimal("10.15"),
        cumulative_item_merchandise_refunded_eur=Decimal("10.00"),
    )
    assert pts_1 == 10
    assert merch_1 == Decimal("10.00")

    # Second refund completes full EUR 96.00 repayment -> reverses remaining 80 points
    pts_2, merch_2 = calculate_incremental_earn_reversal(
        earned_points=90,
        qualifying_order_merchandise_eur=Decimal("90.00"),
        net_paid_at_completion_eur=Decimal("96.00"),
        already_reversed_points=pts_1,
        cumulative_non_picking_refunds_eur=Decimal("96.00"),
    )
    assert pts_2 == 80
    assert merch_2 == Decimal("90.00")

    # Idempotent replay once all 90 points are reversed -> 0
    pts_3, _ = calculate_incremental_earn_reversal(
        earned_points=90,
        qualifying_order_merchandise_eur=Decimal("90.00"),
        net_paid_at_completion_eur=Decimal("96.00"),
        already_reversed_points=90,
        cumulative_non_picking_refunds_eur=Decimal("96.00"),
    )
    assert pts_3 == 0
