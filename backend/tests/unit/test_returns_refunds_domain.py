from decimal import Decimal
from uuid import uuid4

import pytest
from app.core.exceptions import InvalidOrderStateTransitionError, ValidationDomainError
from app.modules.catalogue.models import PricingUnit
from app.modules.inventory.models import MANUAL_INVENTORY_REASONS, InventoryMovementReason
from app.modules.orders.models import (
    OrderItemModel,
    OrderStatus,
    PickStatus,
    SubstitutionRecordModel,
)
from app.modules.returns_refunds.models import (
    RefundReasonCode,
    RefundRequestItemModel,
    RefundRequestModel,
    RefundRequestStatus,
    ReturnMethod,
    ReturnStatus,
)
from app.modules.returns_refunds.schemas import (
    RefundRequestApproveRequest,
    RefundRequestCreateRequest,
    ReturnCreateRequest,
    ReturnInspectItemInput,
)
from app.modules.returns_refunds.state_machine import (
    REFUND_REQUEST_ALLOWED_TRANSITIONS,
    RETURN_ALLOWED_TRANSITIONS,
    allocate_approved_amounts_to_items,
    compute_item_consumed_refunds_eur,
    compute_item_fulfilled_qty,
    compute_item_refundable_cap_eur,
    resolve_physical_delivered_product_id,
    validate_inspection_breakdown,
    validate_order_eligible_for_post_fulfilment,
    validate_refund_request_transition,
    validate_return_transition,
)


@pytest.mark.unit
def test_inventory_movement_reason_includes_return_restock_only_for_system_workflows() -> None:
    assert InventoryMovementReason.RETURN_RESTOCK.value == "RETURN_RESTOCK"
    assert InventoryMovementReason.RESTOCK in MANUAL_INVENTORY_REASONS
    assert InventoryMovementReason.RETURN_RESTOCK not in MANUAL_INVENTORY_REASONS


@pytest.mark.unit
def test_refund_request_state_machine_transitions() -> None:
    assert (
        validate_refund_request_transition(
            RefundRequestStatus.REQUESTED, RefundRequestStatus.UNDER_REVIEW
        )
        == RefundRequestStatus.UNDER_REVIEW
    )
    assert (
        validate_refund_request_transition(
            RefundRequestStatus.REQUESTED, RefundRequestStatus.APPROVED
        )
        == RefundRequestStatus.APPROVED
    )
    assert (
        validate_refund_request_transition(
            RefundRequestStatus.UNDER_REVIEW, RefundRequestStatus.REJECTED
        )
        == RefundRequestStatus.REJECTED
    )
    assert (
        validate_refund_request_transition(
            RefundRequestStatus.APPROVED, RefundRequestStatus.REFUNDED
        )
        == RefundRequestStatus.REFUNDED
    )

    for terminal in (
        RefundRequestStatus.REFUNDED,
        RefundRequestStatus.REJECTED,
        RefundRequestStatus.CANCELLED,
    ):
        assert REFUND_REQUEST_ALLOWED_TRANSITIONS[terminal] == frozenset()
        with pytest.raises(InvalidOrderStateTransitionError):
            validate_refund_request_transition(terminal, RefundRequestStatus.APPROVED)

    with pytest.raises(InvalidOrderStateTransitionError):
        validate_refund_request_transition(
            RefundRequestStatus.REQUESTED, RefundRequestStatus.REFUNDED
        )


@pytest.mark.unit
def test_return_state_machine_transitions() -> None:
    assert (
        validate_return_transition(ReturnStatus.REQUESTED, ReturnStatus.AUTHORIZED)
        == ReturnStatus.AUTHORIZED
    )
    assert (
        validate_return_transition(ReturnStatus.AUTHORIZED, ReturnStatus.RECEIVED)
        == ReturnStatus.RECEIVED
    )
    assert (
        validate_return_transition(ReturnStatus.RECEIVED, ReturnStatus.INSPECTED)
        == ReturnStatus.INSPECTED
    )

    for terminal in (
        ReturnStatus.INSPECTED,
        ReturnStatus.REJECTED,
        ReturnStatus.CANCELLED,
    ):
        assert RETURN_ALLOWED_TRANSITIONS[terminal] == frozenset()
        with pytest.raises(InvalidOrderStateTransitionError):
            validate_return_transition(terminal, ReturnStatus.RECEIVED)

    with pytest.raises(InvalidOrderStateTransitionError):
        validate_return_transition(ReturnStatus.REQUESTED, ReturnStatus.INSPECTED)


@pytest.mark.unit
def test_order_eligibility_and_fulfilled_substitution_calculations() -> None:
    for eligible in (
        OrderStatus.DELIVERED,
        OrderStatus.COLLECTED,
        OrderStatus.PARTIALLY_REFUNDED,
    ):
        validate_order_eligible_for_post_fulfilment(eligible)

    for ineligible in (
        OrderStatus.PENDING_PAYMENT,
        OrderStatus.CONFIRMED,
        OrderStatus.PICKING,
        OrderStatus.PACKED,
        OrderStatus.OUT_FOR_DELIVERY,
        OrderStatus.READY_FOR_COLLECTION,
        OrderStatus.CANCELLED,
    ):
        with pytest.raises(InvalidOrderStateTransitionError):
            validate_order_eligible_for_post_fulfilment(ineligible)

    orig_prod = uuid4()
    sub_prod = uuid4()
    picked_item = OrderItemModel(
        id=uuid4(),
        order_id=uuid4(),
        product_id=orig_prod,
        product_name_snapshot="Milk 2L",
        sku_snapshot="MLK-2L",
        tax_category_code_snapshot="ZERO",
        pricing_unit=PricingUnit.UNIT.value,
        ordered_qty=Decimal("3.000"),
        picked_qty=Decimal("2.000"),
        unit_price_incl_vat=Decimal("2.50"),
        discount_allocated=Decimal("0.00"),
        vat_rate=Decimal("0.0000"),
        vat_amount=Decimal("0.00"),
        deposit_amount=Decimal("0.00"),
        line_total=Decimal("7.50"),
        pick_status=PickStatus.PICKED.value,
    )
    assert compute_item_fulfilled_qty(picked_item) == Decimal("2.000")
    assert resolve_physical_delivered_product_id(picked_item, None) == orig_prod
    assert compute_item_refundable_cap_eur(picked_item, None) == Decimal("5.00")

    oos_item = OrderItemModel(
        id=uuid4(),
        order_id=picked_item.order_id,
        product_id=orig_prod,
        product_name_snapshot="OOS Item",
        sku_snapshot="OOS-1",
        tax_category_code_snapshot="ZERO",
        pricing_unit=PricingUnit.UNIT.value,
        ordered_qty=Decimal("2.000"),
        picked_qty=Decimal("0.000"),
        unit_price_incl_vat=Decimal("4.00"),
        discount_allocated=Decimal("0.00"),
        vat_rate=Decimal("0.0000"),
        vat_amount=Decimal("0.00"),
        deposit_amount=Decimal("0.00"),
        line_total=Decimal("8.00"),
        pick_status=PickStatus.OUT_OF_STOCK.value,
    )
    assert compute_item_fulfilled_qty(oos_item) == Decimal("0.000")
    assert compute_item_refundable_cap_eur(oos_item, None) == Decimal("0.00")

    sub_item = OrderItemModel(
        id=uuid4(),
        order_id=picked_item.order_id,
        product_id=orig_prod,
        product_name_snapshot="Sourdough",
        sku_snapshot="BRD-1",
        tax_category_code_snapshot="ZERO",
        pricing_unit=PricingUnit.UNIT.value,
        ordered_qty=Decimal("1.000"),
        picked_qty=Decimal("1.000"),
        unit_price_incl_vat=Decimal("4.00"),
        discount_allocated=Decimal("0.00"),
        vat_rate=Decimal("0.0000"),
        vat_amount=Decimal("0.00"),
        deposit_amount=Decimal("0.00"),
        line_total=Decimal("4.00"),
        pick_status=PickStatus.SUBSTITUTED.value,
    )
    sub_rec = SubstitutionRecordModel(
        id=uuid4(),
        order_item_id=sub_item.id,
        original_product_id=orig_prod,
        substitute_product_id=sub_prod,
        substitute_name_snapshot="Granary Loaf",
        original_unit_price=Decimal("4.00"),
        substitute_unit_price=Decimal("3.00"),
        refund_delta_eur=Decimal("1.00"),
        picker_user_id=uuid4(),
    )
    assert resolve_physical_delivered_product_id(sub_item, sub_rec) == sub_prod
    assert compute_item_refundable_cap_eur(sub_item, sub_rec) == Decimal("3.00")


@pytest.mark.unit
def test_inspection_breakdown_and_schema_validation_rules() -> None:
    validate_inspection_breakdown(
        received_qty=Decimal("3.000"),
        restockable_qty=Decimal("1.000"),
        damaged_qty=Decimal("1.000"),
        disposed_qty=Decimal("1.000"),
        pricing_unit=PricingUnit.UNIT,
        sku="MLK-2L",
    )

    with pytest.raises(ValidationDomainError) as mismatch:
        validate_inspection_breakdown(
            received_qty=Decimal("2.000"),
            restockable_qty=Decimal("1.000"),
            damaged_qty=Decimal("0.000"),
            disposed_qty=Decimal("0.000"),
            pricing_unit=PricingUnit.UNIT,
            sku="MLK-2L",
        )
    assert mismatch.value.code == "INSPECTION_QTY_MISMATCH"

    with pytest.raises(ValidationDomainError):
        validate_inspection_breakdown(
            received_qty=Decimal("1.000"),
            restockable_qty=Decimal("0.500"),
            damaged_qty=Decimal("0.500"),
            disposed_qty=Decimal("0.000"),
            pricing_unit=PricingUnit.UNIT,
            sku="MLK-2L",
        )

    validate_inspection_breakdown(
        received_qty=Decimal("1.250"),
        restockable_qty=Decimal("0.750"),
        damaged_qty=Decimal("0.500"),
        disposed_qty=Decimal("0.000"),
        pricing_unit=PricingUnit.KG,
        sku="POT-KG",
    )

    with pytest.raises(ValueError):
        RefundRequestCreateRequest.model_validate(
            {
                "reason_code": RefundReasonCode.DAMAGED_OR_SPOILED.value,
                "reason": "Bruised apples",
                "requested_amount": 3.5,
            }
        )
    with pytest.raises(ValueError):
        RefundRequestApproveRequest.model_validate({"approved_amount": "0.00"})
    with pytest.raises(ValueError):
        ReturnCreateRequest.model_validate(
            {
                "return_method": ReturnMethod.IN_STORE_DROP_OFF.value,
                "reason": "  ",
                "items": [{"order_item_id": str(uuid4()), "requested_qty": "1"}],
            }
        )
    with pytest.raises(ValueError):
        ReturnInspectItemInput.model_validate(
            {
                "return_item_id": str(uuid4()),
                "restockable_qty": "-1",
                "damaged_qty": "1",
                "disposed_qty": "0",
            }
        )


@pytest.mark.unit
def test_cumulative_item_refund_consumption_and_approval_allocation() -> None:
    order_id = uuid4()
    cust_id = uuid4()
    user_id = uuid4()
    prod_id = uuid4()
    oi_a = uuid4()
    oi_b = uuid4()

    req_approved = RefundRequestModel(
        id=uuid4(),
        request_number="RFR-1",
        order_id=order_id,
        customer_id=cust_id,
        requested_by_user_id=user_id,
        status=RefundRequestStatus.APPROVED.value,
        reason_code=RefundReasonCode.DAMAGED_OR_SPOILED.value,
        reason="Damaged pack",
        requires_return=False,
        requested_amount=Decimal("6.00"),
        approved_amount=Decimal("4.50"),
    )
    req_pending = RefundRequestModel(
        id=uuid4(),
        request_number="RFR-2",
        order_id=order_id,
        customer_id=cust_id,
        requested_by_user_id=user_id,
        status=RefundRequestStatus.REQUESTED.value,
        reason_code=RefundReasonCode.QUALITY_ISSUE.value,
        reason="Open review",
        requires_return=False,
        requested_amount=Decimal("2.00"),
    )
    req_rejected = RefundRequestModel(
        id=uuid4(),
        request_number="RFR-3",
        order_id=order_id,
        customer_id=cust_id,
        requested_by_user_id=user_id,
        status=RefundRequestStatus.REJECTED.value,
        reason_code=RefundReasonCode.OTHER.value,
        reason="Rejected",
        requires_return=False,
        requested_amount=Decimal("5.00"),
    )

    line_a_app = RefundRequestItemModel(
        id=uuid4(),
        refund_request_id=req_approved.id,
        order_item_id=oi_a,
        product_id=prod_id,
        requested_qty=Decimal("1.000"),
        requested_amount=Decimal("6.00"),
        approved_amount=Decimal("4.50"),
    )
    line_a_pend = RefundRequestItemModel(
        id=uuid4(),
        refund_request_id=req_pending.id,
        order_item_id=oi_a,
        product_id=prod_id,
        requested_qty=Decimal("1.000"),
        requested_amount=Decimal("2.00"),
    )
    line_a_rej = RefundRequestItemModel(
        id=uuid4(),
        refund_request_id=req_rejected.id,
        order_item_id=oi_a,
        product_id=prod_id,
        requested_qty=Decimal("1.000"),
        requested_amount=Decimal("5.00"),
    )
    rows = [(req_approved, line_a_app), (req_pending, line_a_pend), (req_rejected, line_a_rej)]

    assert compute_item_consumed_refunds_eur(rows, include_pending_requests=True) == {
        oi_a: Decimal("6.50")
    }
    assert compute_item_consumed_refunds_eur(rows, include_pending_requests=False) == {
        oi_a: Decimal("4.50")
    }

    line_alloc_1 = RefundRequestItemModel(
        id=uuid4(),
        refund_request_id=req_pending.id,
        order_item_id=oi_a,
        product_id=prod_id,
        requested_qty=Decimal("1.000"),
        requested_amount=Decimal("6.00"),
    )
    line_alloc_2 = RefundRequestItemModel(
        id=uuid4(),
        refund_request_id=req_pending.id,
        order_item_id=oi_b,
        product_id=prod_id,
        requested_qty=Decimal("1.000"),
        requested_amount=Decimal("4.00"),
    )
    allocs = allocate_approved_amounts_to_items([line_alloc_1, line_alloc_2], Decimal("5.00"))
    assert sum(amount for _, amount in allocs) == Decimal("5.00")
