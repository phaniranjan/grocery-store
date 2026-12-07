from collections.abc import Mapping
from decimal import Decimal
from uuid import UUID

from app.core.exceptions import InvalidOrderStateTransitionError, ValidationDomainError
from app.core.money import ZERO_EUR, quantize_eur
from app.modules.catalogue.models import PricingUnit
from app.modules.orders.models import (
    OrderItemModel,
    OrderStatus,
    PickStatus,
    SubstitutionRecordModel,
)
from app.modules.returns_refunds.models import (
    RefundRequestStatus,
    ReturnItemModel,
    ReturnRequestModel,
    ReturnStatus,
)

_QTY_SCALE = Decimal("0.001")
_UNIT_SCALE = Decimal("1")
_ZERO_QTY = Decimal("0.000")
_MAX_QTY = Decimal("9999999.999")

ELIGIBLE_RETURN_REFUND_ORDER_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.DELIVERED,
        OrderStatus.COLLECTED,
        OrderStatus.PARTIALLY_REFUNDED,
    }
)

REFUND_REQUEST_ALLOWED_TRANSITIONS: dict[RefundRequestStatus, frozenset[RefundRequestStatus]] = {
    RefundRequestStatus.REQUESTED: frozenset(
        {
            RefundRequestStatus.UNDER_REVIEW,
            RefundRequestStatus.APPROVED,
            RefundRequestStatus.REJECTED,
            RefundRequestStatus.CANCELLED,
        }
    ),
    RefundRequestStatus.UNDER_REVIEW: frozenset(
        {
            RefundRequestStatus.APPROVED,
            RefundRequestStatus.REJECTED,
            RefundRequestStatus.CANCELLED,
        }
    ),
    RefundRequestStatus.APPROVED: frozenset({RefundRequestStatus.REFUNDED}),
    RefundRequestStatus.REFUNDED: frozenset(),
    RefundRequestStatus.REJECTED: frozenset(),
    RefundRequestStatus.CANCELLED: frozenset(),
}

RETURN_ALLOWED_TRANSITIONS: dict[ReturnStatus, frozenset[ReturnStatus]] = {
    ReturnStatus.REQUESTED: frozenset(
        {
            ReturnStatus.AUTHORIZED,
            ReturnStatus.RECEIVED,
            ReturnStatus.REJECTED,
            ReturnStatus.CANCELLED,
        }
    ),
    ReturnStatus.AUTHORIZED: frozenset({ReturnStatus.RECEIVED, ReturnStatus.CANCELLED}),
    ReturnStatus.RECEIVED: frozenset({ReturnStatus.INSPECTED}),
    ReturnStatus.INSPECTED: frozenset(),
    ReturnStatus.REJECTED: frozenset(),
    ReturnStatus.CANCELLED: frozenset(),
}


def validate_refund_request_transition(
    from_status: RefundRequestStatus | str,
    to_status: RefundRequestStatus | str,
    *,
    allowed_map: Mapping[
        RefundRequestStatus, frozenset[RefundRequestStatus]
    ] = REFUND_REQUEST_ALLOWED_TRANSITIONS,
) -> RefundRequestStatus:
    """Validate a RefundRequestStatus transition and return the target status."""
    try:
        current = (
            from_status
            if isinstance(from_status, RefundRequestStatus)
            else RefundRequestStatus(from_status)
        )
        target = (
            to_status
            if isinstance(to_status, RefundRequestStatus)
            else RefundRequestStatus(to_status)
        )
    except ValueError as exc:
        raise InvalidOrderStateTransitionError(
            f"Unsupported refund request transition from '{from_status}' to '{to_status}'."
        ) from exc

    if target not in allowed_map.get(current, frozenset()):
        raise InvalidOrderStateTransitionError(
            f"Cannot transition refund request from {current.value} to {target.value}."
        )
    return target


def validate_return_transition(
    from_status: ReturnStatus | str,
    to_status: ReturnStatus | str,
    *,
    allowed_map: Mapping[ReturnStatus, frozenset[ReturnStatus]] = RETURN_ALLOWED_TRANSITIONS,
) -> ReturnStatus:
    """Validate a ReturnStatus transition and return the target status."""
    try:
        current = (
            from_status if isinstance(from_status, ReturnStatus) else ReturnStatus(from_status)
        )
        target = to_status if isinstance(to_status, ReturnStatus) else ReturnStatus(to_status)
    except ValueError as exc:
        raise InvalidOrderStateTransitionError(
            f"Unsupported return status transition from '{from_status}' to '{to_status}'."
        ) from exc

    if target not in allowed_map.get(current, frozenset()):
        raise InvalidOrderStateTransitionError(
            f"Cannot transition return from {current.value} to {target.value}."
        )
    return target


def validate_order_eligible_for_post_fulfilment(order_status: OrderStatus | str) -> OrderStatus:
    """Ensure post-fulfilment refund requests and returns only target settled orders."""
    try:
        current = (
            order_status if isinstance(order_status, OrderStatus) else OrderStatus(order_status)
        )
    except ValueError as exc:
        raise InvalidOrderStateTransitionError(
            f"Unsupported order status '{order_status}' for refunds or returns."
        ) from exc

    if current not in ELIGIBLE_RETURN_REFUND_ORDER_STATUSES:
        raise InvalidOrderStateTransitionError(
            f"Order in status {current.value} is not eligible for post-fulfilment "
            "refunds or returns."
        )
    return current


def compute_item_fulfilled_qty(order_item: OrderItemModel) -> Decimal:
    """Return actual delivered/collected quantity accounting for OUT_OF_STOCK and partial picks."""
    if order_item.pick_status == PickStatus.OUT_OF_STOCK.value:
        return _ZERO_QTY
    raw = order_item.picked_qty if order_item.picked_qty is not None else order_item.ordered_qty
    return max(_ZERO_QTY, Decimal(raw).quantize(_QTY_SCALE))


def resolve_physical_delivered_product_id(
    order_item: OrderItemModel,
    substitution: SubstitutionRecordModel | None,
) -> UUID:
    """Resolve the physical product SKU actually handed to the customer."""
    if order_item.pick_status == PickStatus.SUBSTITUTED.value and substitution is not None:
        return substitution.substitute_product_id
    return order_item.product_id


def compute_item_refundable_cap_eur(
    order_item: OrderItemModel,
    substitution: SubstitutionRecordModel | None,
) -> Decimal:
    """Compute maximum net refundable EUR for one line item after picking/substitution credits."""
    fulfilled = compute_item_fulfilled_qty(order_item)
    if fulfilled <= _ZERO_QTY or order_item.ordered_qty <= _ZERO_QTY:
        return ZERO_EUR
    if fulfilled >= order_item.ordered_qty:
        gross_fulfilled = quantize_eur(order_item.line_total)
    else:
        gross_fulfilled = quantize_eur((order_item.line_total * fulfilled) / order_item.ordered_qty)
    delta = quantize_eur(substitution.refund_delta_eur) if substitution is not None else ZERO_EUR
    return max(ZERO_EUR, quantize_eur(gross_fulfilled - delta))


def compute_return_item_consumed_qty(parent: ReturnRequestModel, item: ReturnItemModel) -> Decimal:
    """Return quantity consumed against fulfilled_qty by an active or completed return."""
    if parent.status in (ReturnStatus.REJECTED.value, ReturnStatus.CANCELLED.value):
        return _ZERO_QTY
    if parent.status in (ReturnStatus.RECEIVED.value, ReturnStatus.INSPECTED.value):
        return Decimal(item.received_qty).quantize(_QTY_SCALE)
    return Decimal(item.requested_qty).quantize(_QTY_SCALE)


def validate_unit_or_kg_qty(
    qty: Decimal,
    pricing_unit: PricingUnit,
    *,
    label: str,
    allow_zero: bool = False,
) -> Decimal:
    """Validate quantity precision (3dp max, integer for UNIT products) and sign."""
    if qty < _ZERO_QTY or (not allow_zero and qty <= _ZERO_QTY):
        raise ValidationDomainError(
            f"{label} must be {'non-negative' if allow_zero else 'greater than zero'}.",
            code="INVALID_QUANTITY",
        )
    if qty > _MAX_QTY or qty != qty.quantize(_QTY_SCALE):
        raise ValidationDomainError(
            f"{label} exceeds Numeric(10, 3) precision or scale limits.",
            code="INVALID_QUANTITY",
        )
    if pricing_unit == PricingUnit.UNIT and qty != qty.quantize(_UNIT_SCALE):
        raise ValidationDomainError(
            f"{label} for UNIT-priced products must be a whole number.",
            code="INVALID_QUANTITY",
        )
    return qty.quantize(_QTY_SCALE)


def validate_inspection_breakdown(
    *,
    received_qty: Decimal,
    restockable_qty: Decimal,
    damaged_qty: Decimal,
    disposed_qty: Decimal,
    pricing_unit: PricingUnit,
    sku: str,
) -> tuple[Decimal, Decimal, Decimal]:
    """Validate return inspection disposition quantities conserve received_qty exactly."""
    recv = validate_unit_or_kg_qty(received_qty, pricing_unit, label=f"{sku} received_qty")
    restock = validate_unit_or_kg_qty(
        restockable_qty, pricing_unit, label=f"{sku} restockable_qty", allow_zero=True
    )
    damaged = validate_unit_or_kg_qty(
        damaged_qty, pricing_unit, label=f"{sku} damaged_qty", allow_zero=True
    )
    disposed = validate_unit_or_kg_qty(
        disposed_qty, pricing_unit, label=f"{sku} disposed_qty", allow_zero=True
    )
    total = (restock + damaged + disposed).quantize(_QTY_SCALE)
    if total != recv:
        raise ValidationDomainError(
            f"Inspection disposition quantities ({total}) must equal received_qty ({recv}) "
            f"for SKU '{sku}'.",
            code="INSPECTION_QTY_MISMATCH",
            details=[
                {
                    "sku": sku,
                    "received_qty": str(recv),
                    "restockable_qty": str(restock),
                    "damaged_qty": str(damaged),
                    "disposed_qty": str(disposed),
                }
            ],
        )
    return restock, damaged, disposed
