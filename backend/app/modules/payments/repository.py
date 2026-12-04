from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.checkout.repository import CheckoutRepository, SqlAlchemyCheckoutRepository
from app.modules.inventory.models import InventoryMovementModel
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import OrderModel, StockReservationModel
from app.modules.payments.models import (
    PaymentModel,
    RefundModel,
    WebhookEventModel,
)


class PaymentWebhookRepository(CheckoutRepository, Protocol):
    """Persistence contract for payment webhooks, refunds, and stale recovery."""

    async def try_insert_webhook_event(self, event: WebhookEventModel) -> bool: ...

    async def get_webhook_event_for_update(
        self, stripe_event_id: str
    ) -> WebhookEventModel | None: ...

    async def get_payment_by_stripe_intent_id(
        self, payment_intent_id: str, *, for_update: bool = False
    ) -> PaymentModel | None: ...

    async def list_refunds_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[RefundModel]: ...

    async def add_refund(self, refund: RefundModel) -> RefundModel: ...

    async def add_inventory_movements(self, movements: list[InventoryMovementModel]) -> None: ...

    async def enqueue_outbox_job_idempotent(self, job: OutboxJobModel) -> bool: ...

    async def list_stale_pending_order_candidates(
        self,
        *,
        stale_created_before: datetime,
        now: datetime,
        limit: int,
    ) -> list[tuple[UUID, str, Decimal, str | None, datetime | None]]: ...

    async def list_pending_refund_candidates(
        self,
        *,
        stale_before: datetime,
        limit: int,
    ) -> list[tuple[UUID, UUID, str, Decimal, str]]: ...


class SqlAlchemyPaymentWebhookRepository(SqlAlchemyCheckoutRepository):
    """Async SQLAlchemy repository for webhooks, refunds, stock commit, and recovery."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def try_insert_webhook_event(self, event: WebhookEventModel) -> bool:
        stmt = (
            pg_insert(WebhookEventModel)
            .values(
                id=event.id,
                stripe_event_id=event.stripe_event_id,
                event_type=event.event_type,
                payload_hash=event.payload_hash,
                status=event.status,
                received_at=event.received_at,
                processed_at=None,
            )
            .on_conflict_do_nothing(index_elements=["stripe_event_id"])
            .returning(WebhookEventModel.id)
        )
        inserted_id = (await self._session.scalars(stmt)).first()
        return inserted_id is not None

    async def get_webhook_event_for_update(self, stripe_event_id: str) -> WebhookEventModel | None:
        stmt = (
            select(WebhookEventModel)
            .where(WebhookEventModel.stripe_event_id == stripe_event_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(stmt)).first()

    async def get_payment_by_stripe_intent_id(
        self, payment_intent_id: str, *, for_update: bool = False
    ) -> PaymentModel | None:
        stmt = select(PaymentModel).where(
            PaymentModel.stripe_payment_intent_id == payment_intent_id
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_refunds_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[RefundModel]:
        stmt = (
            select(RefundModel)
            .where(RefundModel.order_id == order_id)
            .order_by(RefundModel.created_at.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())

    async def add_refund(self, refund: RefundModel) -> RefundModel:
        self._session.add(refund)
        return refund

    async def add_inventory_movements(self, movements: list[InventoryMovementModel]) -> None:
        for movement in movements:
            self._session.add(movement)

    async def enqueue_outbox_job_idempotent(self, job: OutboxJobModel) -> bool:
        stmt = (
            pg_insert(OutboxJobModel)
            .values(
                id=job.id,
                job_type=job.job_type,
                dedupe_key=job.dedupe_key,
                payload=job.payload,
                status=job.status or "PENDING",
                attempts=0 if job.attempts is None else job.attempts,
                max_attempts=5 if job.max_attempts is None else job.max_attempts,
                next_retry_at=job.next_retry_at,
                created_at=job.created_at,
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
            .returning(OutboxJobModel.id)
        )
        inserted_id = (await self._session.scalars(stmt)).first()
        return inserted_id is not None

    async def list_stale_pending_order_candidates(
        self,
        *,
        stale_created_before: datetime,
        now: datetime,
        limit: int,
    ) -> list[tuple[UUID, str, Decimal, str | None, datetime | None]]:
        min_expiry_sq = (
            select(
                StockReservationModel.order_id.label("order_id"),
                func.min(StockReservationModel.expires_at).label("min_expires_at"),
            )
            .where(StockReservationModel.status == "ACTIVE")
            .group_by(StockReservationModel.order_id)
            .subquery()
        )
        stmt = (
            select(
                OrderModel.id,
                OrderModel.order_number,
                OrderModel.total_amount,
                PaymentModel.stripe_payment_intent_id,
                min_expiry_sq.c.min_expires_at,
            )
            .outerjoin(PaymentModel, PaymentModel.order_id == OrderModel.id)
            .outerjoin(min_expiry_sq, min_expiry_sq.c.order_id == OrderModel.id)
            .where(
                OrderModel.status == "PENDING_PAYMENT",
                (
                    (OrderModel.created_at <= stale_created_before)
                    | (min_expiry_sq.c.min_expires_at <= now)
                ),
            )
            .order_by(OrderModel.created_at.asc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1], row[2], row[3], row[4]) for row in rows]

    async def list_pending_refund_candidates(
        self,
        *,
        stale_before: datetime,
        limit: int,
    ) -> list[tuple[UUID, UUID, str, Decimal, str]]:
        stmt = (
            select(
                RefundModel.id,
                RefundModel.order_id,
                PaymentModel.stripe_payment_intent_id,
                RefundModel.amount,
                RefundModel.reason,
            )
            .join(PaymentModel, PaymentModel.id == RefundModel.payment_id)
            .where(
                RefundModel.status == "PENDING",
                RefundModel.created_at <= stale_before,
            )
            .order_by(RefundModel.created_at.asc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1], row[2], row[3], row[4]) for row in rows]
