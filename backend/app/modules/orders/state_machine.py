from collections.abc import Mapping

from app.core.exceptions import InvalidOrderStateTransitionError
from app.modules.orders.models import OrderStatus

ORDER_ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.PENDING_PAYMENT: frozenset({OrderStatus.CONFIRMED, OrderStatus.CANCELLED}),
    OrderStatus.CONFIRMED: frozenset({OrderStatus.PICKING, OrderStatus.CANCELLED}),
    OrderStatus.PICKING: frozenset({OrderStatus.PACKED, OrderStatus.CANCELLED}),
    OrderStatus.PACKED: frozenset({OrderStatus.OUT_FOR_DELIVERY, OrderStatus.READY_FOR_COLLECTION}),
    OrderStatus.OUT_FOR_DELIVERY: frozenset({OrderStatus.DELIVERED}),
    OrderStatus.READY_FOR_COLLECTION: frozenset({OrderStatus.COLLECTED}),
    OrderStatus.DELIVERED: frozenset({OrderStatus.PARTIALLY_REFUNDED}),
    OrderStatus.COLLECTED: frozenset({OrderStatus.PARTIALLY_REFUNDED}),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.PARTIALLY_REFUNDED: frozenset(),
}

ADMIN_PATCH_ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.CONFIRMED: frozenset({OrderStatus.PICKING, OrderStatus.CANCELLED}),
    OrderStatus.PICKING: frozenset({OrderStatus.PACKED, OrderStatus.CANCELLED}),
}


def validate_order_transition(
    from_status: OrderStatus | str,
    to_status: OrderStatus | str,
    *,
    allowed_map: Mapping[OrderStatus, frozenset[OrderStatus]] = ORDER_ALLOWED_TRANSITIONS,
) -> OrderStatus:
    """Validate an OrderStatus transition and return the target OrderStatus."""
    try:
        current = from_status if isinstance(from_status, OrderStatus) else OrderStatus(from_status)
        target = to_status if isinstance(to_status, OrderStatus) else OrderStatus(to_status)
    except ValueError as exc:
        raise InvalidOrderStateTransitionError(
            f"Unsupported order status transition from '{from_status}' to '{to_status}'."
        ) from exc

    allowed_targets = allowed_map.get(current, frozenset())
    if target not in allowed_targets:
        raise InvalidOrderStateTransitionError(
            f"Cannot transition order from {current.value} to {target.value}.",
        )
    return target
