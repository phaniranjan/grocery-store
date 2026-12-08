import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    InvalidOrderStateTransitionError,
    NotFoundError,
    ValidationDomainError,
)
from app.core.uow import UnitOfWork
from app.modules.collection.repository import CollectionRepository, SqlAlchemyCollectionRepository
from app.modules.collection.schemas import (
    CollectionHandoverRequest,
    CollectionQueueItemResponse,
    CollectionQueueListResponse,
    CollectionReadyRequest,
)
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import CollectionFulfilmentStatus, OrderStatus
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


class CollectionService:
    """Click & Collect queue, staging zone assignment, pickup verification, and handover."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        repo_factory: Callable[
            [AsyncSession], CollectionRepository
        ] = SqlAlchemyCollectionRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def list_collections(
        self,
        *,
        slot_id: UUID | None = None,
        collection_status: CollectionFulfilmentStatus | None = None,
        order_status: OrderStatus | None = None,
        pickup_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> CollectionQueueListResponse:
        """List Click & Collect orders ordered by slot window and creation time."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_collection_queue(
                slot_id=slot_id,
                collection_status=(
                    collection_status.value if collection_status is not None else None
                ),
                order_status=order_status.value if order_status is not None else None,
                pickup_code=pickup_code,
                limit=limit,
                offset=offset,
            )
            counts_by_order = await repo.count_order_items_by_order_ids(
                [o.id for o, _, _, _ in rows]
            )
            items = [
                CollectionQueueItemResponse(
                    order_id=order.id,
                    order_number=order.order_number,
                    order_status=OrderStatus(order.status),
                    slot_id=order.slot_id,
                    slot=to_slot_summary(slot),
                    item_count=counts_by_order.get(order.id, 0),
                    total_amount=order.total_amount,
                    customer_name=(
                        f"{profile.first_name} {profile.last_name}".strip()
                        if profile is not None
                        else None
                    ),
                    customer_phone=profile.phone if profile is not None else None,
                    customer_notes=order.customer_notes,
                    staging_zone=collection.staging_zone,
                    collection_status=CollectionFulfilmentStatus(collection.status),
                    ready_at=collection.ready_at,
                    collected_at=collection.collected_at,
                    verified_by_user_id=collection.verified_by_user_id,
                    order_created_at=order.created_at,
                )
                for order, collection, slot, profile in rows
            ]
            return CollectionQueueListResponse(
                items=items,
                total=total,
                limit=limit,
                offset=offset,
            )

    async def mark_ready(
        self,
        order_id: UUID,
        payload: CollectionReadyRequest,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> OrderDetailResponse:
        """Stage a PACKED collection order in staging_zone and mark READY_FOR_COLLECTION."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.fulfilment_type != FulfilmentType.COLLECTION.value:
                raise ConflictError(
                    "Only COLLECTION orders can be staged at the collection desk.",
                    code="INVALID_FULFILMENT_TYPE",
                )

            previous_status = order.status
            validate_order_transition(previous_status, OrderStatus.READY_FOR_COLLECTION)

            collection = await repo.get_collection_fulfilment_by_order(order.id, for_update=True)
            if collection is None:
                raise ConflictError(
                    "Order is missing its collection fulfilment record.",
                    code="COLLECTION_FULFILMENT_MISSING",
                )
            if collection.status != CollectionFulfilmentStatus.STAGING.value:
                raise ConflictError(
                    f"Collection fulfilment in state {collection.status} cannot be marked READY.",
                    code="INVALID_COLLECTION_STATE_TRANSITION",
                )

            order.status = OrderStatus.READY_FOR_COLLECTION.value
            order.version = (order.version or 1) + 1
            order.updated_at = now
            collection.status = CollectionFulfilmentStatus.READY.value
            collection.staging_zone = payload.staging_zone
            collection.ready_at = now

            reason = payload.note or f"Staged at {payload.staging_zone} and ready for collection."
            await record_order_transition_logs(
                repo,
                order=order,
                from_status=previous_status,
                to_status=OrderStatus.READY_FOR_COLLECTION.value,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                audit_action="COLLECTION_STAGED_READY",
                history_reason=reason,
                now=now,
                ip_address=ip_address,
                request_id=request_id,
                extra_after={
                    "collection_status": collection.status,
                    "staging_zone": payload.staging_zone,
                },
            )
            await repo.enqueue_outbox_job_idempotent(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=f"order_ready_for_collection:{order.id}",
                    payload={
                        "event": "ORDER_READY_FOR_COLLECTION",
                        "order_id": str(order.id),
                        "order_number": order.order_number,
                        "customer_id": str(order.customer_id),
                        "pickup_code": collection.pickup_code,
                        "staging_zone": payload.staging_zone,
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

    async def collect_order(
        self,
        order_id: UUID,
        payload: CollectionHandoverRequest,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> OrderDetailResponse:
        """Verify customer pickup_code and complete Click & Collect handover."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            if order.fulfilment_type != FulfilmentType.COLLECTION.value:
                raise ConflictError(
                    "Only COLLECTION orders support pickup handover.",
                    code="INVALID_FULFILMENT_TYPE",
                )
            if order.status != OrderStatus.READY_FOR_COLLECTION.value:
                raise InvalidOrderStateTransitionError(
                    f"Cannot hand over collection order when status is {order.status}."
                )

            collection = await repo.get_collection_fulfilment_by_order(order.id, for_update=True)
            if collection is None:
                raise ConflictError(
                    "Order is missing its collection fulfilment record.",
                    code="COLLECTION_FULFILMENT_MISSING",
                )
            if collection.status != CollectionFulfilmentStatus.READY.value:
                raise ConflictError(
                    f"Collection fulfilment in state {collection.status} cannot be handed over.",
                    code="INVALID_COLLECTION_STATE_TRANSITION",
                )

            if not secrets.compare_digest(
                payload.pickup_code.upper(),
                collection.pickup_code.upper(),
            ):
                raise ValidationDomainError(
                    "Provided pickup code does not match this order.",
                    code="INVALID_PICKUP_CODE",
                )

            previous_status = order.status
            validate_order_transition(previous_status, OrderStatus.COLLECTED)
            order.status = OrderStatus.COLLECTED.value
            order.version = (order.version or 1) + 1
            order.updated_at = now
            collection.status = CollectionFulfilmentStatus.COLLECTED.value
            collection.collected_at = now
            collection.verified_by_user_id = actor_user_id

            reason = payload.note or "Pickup code verified and order handed over to customer."
            await record_order_transition_logs(
                repo,
                order=order,
                from_status=previous_status,
                to_status=OrderStatus.COLLECTED.value,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                audit_action="COLLECTION_HANDED_OVER",
                history_reason=reason,
                now=now,
                ip_address=ip_address,
                request_id=request_id,
                extra_after={
                    "collection_status": collection.status,
                    "verified_by_user_id": str(actor_user_id),
                },
            )
            await repo.enqueue_outbox_job_idempotent(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=f"order_collected:{order.id}",
                    payload={
                        "event": "ORDER_COLLECTED",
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
            if isinstance(uow.session, AsyncSession):
                from app.modules.loyalty.service import award_points_for_completed_order_in_tx

                await award_points_for_completed_order_in_tx(
                    uow.session,
                    order=order,
                    now=now,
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
