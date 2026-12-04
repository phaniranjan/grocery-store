from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, InvalidOrderStateTransitionError, NotFoundError
from app.core.uow import UnitOfWork
from app.modules.delivery.repository import DeliveryRepository, SqlAlchemyDeliveryRepository
from app.modules.delivery.schemas import (
    DeliveryCompleteRequest,
    DeliveryCompletionOutcome,
    DeliveryDispatchRequest,
    DeliveryManifestItemResponse,
    DeliveryManifestListResponse,
)
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import DeliveryFulfilmentStatus, OrderStatus
from app.modules.orders.schemas import OrderDetailResponse
from app.modules.orders.service import (
    hydrate_order_detail,
    record_order_transition_logs,
    to_slot_summary,
)
from app.modules.orders.state_machine import validate_order_transition
from app.modules.slots.models import FulfilmentType


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DeliveryService:
    """Home delivery route manifest, dispatch, and drop-off completion operations."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        repo_factory: Callable[[AsyncSession], DeliveryRepository] = SqlAlchemyDeliveryRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def get_manifest(
        self,
        *,
        slot_id: UUID | None = None,
        delivery_status: DeliveryFulfilmentStatus | None = None,
        order_status: OrderStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> DeliveryManifestListResponse:
        """Return route-ordered home delivery orders for dispatch and driver execution."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_delivery_manifest(
                slot_id=slot_id,
                delivery_status=delivery_status.value if delivery_status is not None else None,
                order_status=order_status.value if order_status is not None else None,
                limit=limit,
                offset=offset,
            )
            counts_by_order = await repo.count_order_items_by_order_ids([o.id for o, _, _ in rows])
            items = [
                DeliveryManifestItemResponse(
                    order_id=order.id,
                    order_number=order.order_number,
                    order_status=OrderStatus(order.status),
                    slot_id=order.slot_id,
                    slot=to_slot_summary(slot),
                    item_count=counts_by_order.get(order.id, 0),
                    total_amount=order.total_amount,
                    customer_notes=order.customer_notes,
                    delivery_status=DeliveryFulfilmentStatus(delivery.status),
                    recipient_name=delivery.recipient_name,
                    phone=delivery.phone,
                    line_1=delivery.line_1,
                    line_2=delivery.line_2,
                    city=delivery.city,
                    county=delivery.county,
                    eircode=delivery.eircode,
                    delivery_notes=delivery.delivery_notes,
                    driver_name=delivery.driver_name,
                    dispatched_at=delivery.dispatched_at,
                    delivered_at=delivery.delivered_at,
                    order_created_at=order.created_at,
                )
                for order, delivery, slot in rows
            ]
            return DeliveryManifestListResponse(
                items=items,
                total=total,
                limit=limit,
                offset=offset,
            )

    async def dispatch_order(
        self,
        order_id: UUID,
        payload: DeliveryDispatchRequest,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> OrderDetailResponse:
        """Dispatch a PACKED delivery order (or re-dispatch after a FAILED attempt)."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.fulfilment_type != FulfilmentType.DELIVERY.value:
                raise ConflictError(
                    "Only DELIVERY orders can be dispatched.",
                    code="INVALID_FULFILMENT_TYPE",
                )

            delivery = await repo.get_delivery_fulfilment_by_order(order.id, for_update=True)
            if delivery is None:
                raise ConflictError(
                    "Order is missing its delivery fulfilment record.",
                    code="DELIVERY_FULFILMENT_MISSING",
                )

            previous_status = order.status
            if previous_status == OrderStatus.OUT_FOR_DELIVERY.value:
                if delivery.status != DeliveryFulfilmentStatus.FAILED.value:
                    raise InvalidOrderStateTransitionError(
                        "Order is already OUT_FOR_DELIVERY and cannot be dispatched again."
                    )
            else:
                validate_order_transition(previous_status, OrderStatus.OUT_FOR_DELIVERY)
                if delivery.status != DeliveryFulfilmentStatus.PENDING.value:
                    raise ConflictError(
                        f"Delivery fulfilment in state {delivery.status} cannot be dispatched.",
                        code="INVALID_DELIVERY_STATE_TRANSITION",
                    )

            order.status = OrderStatus.OUT_FOR_DELIVERY.value
            order.version = (order.version or 1) + 1
            order.updated_at = now
            delivery.status = DeliveryFulfilmentStatus.OUT_FOR_DELIVERY.value
            delivery.driver_name = payload.driver_name
            delivery.dispatched_at = now

            reason = payload.note or f"Dispatched with driver {payload.driver_name}."
            await record_order_transition_logs(
                repo,
                order=order,
                from_status=previous_status,
                to_status=OrderStatus.OUT_FOR_DELIVERY.value,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                audit_action="DELIVERY_DISPATCHED",
                history_reason=reason,
                now=now,
                ip_address=ip_address,
                request_id=request_id,
                extra_after={
                    "delivery_status": delivery.status,
                    "driver_name": payload.driver_name,
                },
            )
            await repo.enqueue_outbox_job_idempotent(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=f"order_out_for_delivery:{order.id}:{order.version}",
                    payload={
                        "event": "ORDER_OUT_FOR_DELIVERY",
                        "order_id": str(order.id),
                        "order_number": order.order_number,
                        "customer_id": str(order.customer_id),
                        "driver_name": payload.driver_name,
                    },
                    next_retry_at=now,
                    status="PENDING",
                    attempts=0,
                    max_attempts=5,
                    created_at=now,
                )
            )
            await uow.commit()

        return await self._load_order_detail(order_id)

    async def complete_order(
        self,
        order_id: UUID,
        payload: DeliveryCompleteRequest,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> OrderDetailResponse:
        """Record final drop-off DELIVERED completion or a FAILED delivery attempt."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.fulfilment_type != FulfilmentType.DELIVERY.value:
                raise ConflictError(
                    "Only DELIVERY orders support delivery completion.",
                    code="INVALID_FULFILMENT_TYPE",
                )
            if order.status != OrderStatus.OUT_FOR_DELIVERY.value:
                raise InvalidOrderStateTransitionError(
                    f"Cannot record delivery completion when order status is {order.status}."
                )

            delivery = await repo.get_delivery_fulfilment_by_order(order.id, for_update=True)
            if delivery is None:
                raise ConflictError(
                    "Order is missing its delivery fulfilment record.",
                    code="DELIVERY_FULFILMENT_MISSING",
                )
            if delivery.status != DeliveryFulfilmentStatus.OUT_FOR_DELIVERY.value:
                raise ConflictError(
                    f"Delivery fulfilment in state {delivery.status} cannot be completed.",
                    code="INVALID_DELIVERY_STATE_TRANSITION",
                )

            previous_status = order.status
            if payload.outcome == DeliveryCompletionOutcome.DELIVERED:
                validate_order_transition(previous_status, OrderStatus.DELIVERED)
                order.status = OrderStatus.DELIVERED.value
                order.version = (order.version or 1) + 1
                order.updated_at = now
                delivery.status = DeliveryFulfilmentStatus.DELIVERED.value
                delivery.delivered_at = now
                reason = payload.reason or "Delivered to customer address."
                await record_order_transition_logs(
                    repo,
                    order=order,
                    from_status=previous_status,
                    to_status=OrderStatus.DELIVERED.value,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    audit_action="DELIVERY_COMPLETED",
                    history_reason=reason,
                    now=now,
                    ip_address=ip_address,
                    request_id=request_id,
                    extra_after={"delivery_status": delivery.status},
                )
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"order_delivered:{order.id}",
                        payload={
                            "event": "ORDER_DELIVERED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )
            else:
                order.version = (order.version or 1) + 1
                order.updated_at = now
                delivery.status = DeliveryFulfilmentStatus.FAILED.value
                reason = payload.reason or "Delivery attempt failed."
                await record_order_transition_logs(
                    repo,
                    order=order,
                    from_status=previous_status,
                    to_status=previous_status,
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    audit_action="DELIVERY_FAILED",
                    history_reason=f"Delivery attempt failed: {reason}",
                    now=now,
                    ip_address=ip_address,
                    request_id=request_id,
                    extra_after={"delivery_status": delivery.status},
                )
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"delivery_failed:{order.id}:{order.version}",
                        payload={
                            "event": "DELIVERY_FAILED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "reason": reason,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )

            await uow.commit()

        return await self._load_order_detail(order_id)

    async def _load_order_detail(self, order_id: UUID) -> OrderDetailResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            return await hydrate_order_detail(repo, order)
