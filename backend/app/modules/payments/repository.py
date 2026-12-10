from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import enrich_outbox_payload_with_correlation
from app.modules.checkout.repository import CheckoutRepository, SqlAlchemyCheckoutRepository
from app.modules.inventory.models import InventoryMovementModel
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import OrderModel, StockReservationModel
from app.modules.payments.models import (
    LocalSimulatedPaymentIntentModel,
    PaymentModel,
    ReconciliationRunModel,
    ReconciliationRunStatus,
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

    async def claim_pending_refund_candidates(
        self,
        *,
        stale_before: datetime,
        now: datetime,
        lease_owner: str,
        lease_expires_at: datetime,
        limit: int,
    ) -> list[tuple[UUID, UUID, str, Decimal, str, str | None]]: ...

    async def release_pending_refund_lease(
        self,
        *,
        refund_id: UUID,
        lease_owner: str,
    ) -> bool: ...

    async def try_insert_simulated_payment_intent(
        self,
        intent: LocalSimulatedPaymentIntentModel,
    ) -> bool: ...

    async def get_simulated_payment_intent(
        self,
        payment_intent_id: str,
        *,
        for_update: bool = False,
    ) -> LocalSimulatedPaymentIntentModel | None: ...

    async def get_simulated_payment_intent_by_order_id(
        self,
        order_id: UUID,
        *,
        for_update: bool = False,
    ) -> LocalSimulatedPaymentIntentModel | None: ...

    async def sync_refund_request_on_refund_succeeded(
        self,
        *,
        refund_id: UUID,
        now: datetime,
    ) -> UUID | None: ...


class ReconciliationRepository(PaymentWebhookRepository, Protocol):
    """Extended persistence contract for daily Stripe vs. ledger reconciliation."""

    async def try_claim_reconciliation_run(
        self,
        *,
        run_id: UUID,
        period_start: datetime,
        period_end: datetime,
        started_at: datetime,
        locked_by: str,
        lease_expires_at: datetime,
    ) -> tuple[ReconciliationRunModel, bool]: ...

    async def get_reconciliation_run_by_id(
        self, run_id: UUID, *, for_update: bool = False
    ) -> ReconciliationRunModel | None: ...

    async def list_reconciliation_runs(
        self,
        *,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ReconciliationRunModel], int]: ...

    async def list_payments_for_reconciliation(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
        stripe_payment_intent_ids: list[str],
    ) -> list[tuple[PaymentModel, str, UUID]]: ...

    async def list_refunds_for_reconciliation(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
        stripe_refund_ids: list[str],
        matched_refund_ids: list[UUID],
    ) -> list[tuple[RefundModel, str]]: ...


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
        payload = (
            enrich_outbox_payload_with_correlation(job.payload)
            if isinstance(job.payload, dict)
            else job.payload
        )
        stmt = (
            pg_insert(OutboxJobModel)
            .values(
                id=job.id,
                job_type=job.job_type,
                dedupe_key=job.dedupe_key,
                payload=payload,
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
                (
                    (RefundModel.locked_by.is_(None))
                    | (~RefundModel.locked_by.startswith("quarantine:"))
                ),
            )
            .order_by(RefundModel.created_at.asc())
            .limit(limit)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1], row[2], row[3], row[4]) for row in rows]

    async def claim_pending_refund_candidates(
        self,
        *,
        stale_before: datetime,
        now: datetime,
        lease_owner: str,
        lease_expires_at: datetime,
        limit: int,
    ) -> list[tuple[UUID, UUID, str, Decimal, str, str | None]]:
        stmt = (
            select(RefundModel)
            .where(
                RefundModel.status == "PENDING",
                RefundModel.created_at <= stale_before,
                (
                    (RefundModel.locked_by.is_(None))
                    | (~RefundModel.locked_by.startswith("quarantine:"))
                ),
                (RefundModel.lease_expires_at.is_(None)) | (RefundModel.lease_expires_at <= now),
            )
            .order_by(RefundModel.created_at.asc(), RefundModel.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        refunds = list((await self._session.scalars(stmt)).all())
        if not refunds:
            return []

        order_ids = list({r.order_id for r in refunds})
        pmt_rows = (
            await self._session.execute(
                select(PaymentModel.order_id, PaymentModel.stripe_payment_intent_id).where(
                    PaymentModel.order_id.in_(order_ids)
                )
            )
        ).all()
        pi_by_order = {row[0]: row[1] for row in pmt_rows}

        claimed: list[tuple[UUID, UUID, str, Decimal, str, str | None]] = []
        for refund in refunds:
            pi_id = pi_by_order.get(refund.order_id)
            if pi_id is None:
                continue
            refund.locked_by = lease_owner
            refund.lease_expires_at = lease_expires_at
            claimed.append(
                (
                    refund.id,
                    refund.order_id,
                    pi_id,
                    refund.amount,
                    refund.reason,
                    refund.stripe_refund_id,
                )
            )
        return claimed

    async def release_pending_refund_lease(
        self,
        *,
        refund_id: UUID,
        lease_owner: str,
    ) -> bool:
        stmt = (
            select(RefundModel)
            .where(RefundModel.id == refund_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        refund = (await self._session.scalars(stmt)).first()
        if refund is None or refund.status != "PENDING" or refund.locked_by != lease_owner:
            return False
        refund.locked_by = None
        refund.lease_expires_at = None
        return True

    async def try_insert_simulated_payment_intent(
        self,
        intent: LocalSimulatedPaymentIntentModel,
    ) -> bool:
        stmt = (
            pg_insert(LocalSimulatedPaymentIntentModel)
            .values(
                id=intent.id,
                payment_intent_id=intent.payment_intent_id,
                order_id=intent.order_id,
                status=intent.status,
                amount_cents=intent.amount_cents,
                amount_received_cents=intent.amount_received_cents,
                currency=intent.currency,
                client_secret=intent.client_secret,
                created_at=intent.created_at,
                updated_at=intent.updated_at,
            )
            .on_conflict_do_nothing(index_elements=["order_id"])
            .returning(LocalSimulatedPaymentIntentModel.id)
        )
        inserted_id = (await self._session.scalars(stmt)).first()
        return inserted_id is not None

    async def get_simulated_payment_intent(
        self,
        payment_intent_id: str,
        *,
        for_update: bool = False,
    ) -> LocalSimulatedPaymentIntentModel | None:
        stmt = select(LocalSimulatedPaymentIntentModel).where(
            LocalSimulatedPaymentIntentModel.payment_intent_id == payment_intent_id
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def get_simulated_payment_intent_by_order_id(
        self,
        order_id: UUID,
        *,
        for_update: bool = False,
    ) -> LocalSimulatedPaymentIntentModel | None:
        stmt = select(LocalSimulatedPaymentIntentModel).where(
            LocalSimulatedPaymentIntentModel.order_id == order_id
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def try_claim_reconciliation_run(
        self,
        *,
        run_id: UUID,
        period_start: datetime,
        period_end: datetime,
        started_at: datetime,
        locked_by: str,
        lease_expires_at: datetime,
    ) -> tuple[ReconciliationRunModel, bool]:
        stmt = (
            pg_insert(ReconciliationRunModel)
            .values(
                id=run_id,
                period_start=period_start,
                period_end=period_end,
                stripe_net_eur=Decimal("0.00"),
                ledger_net_eur=Decimal("0.00"),
                discrepancy_count=0,
                discrepancies_json=[],
                summary_json={},
                status=ReconciliationRunStatus.RUNNING.value,
                locked_by=locked_by,
                lease_expires_at=lease_expires_at,
                started_at=started_at,
                completed_at=None,
                error_message=None,
                created_at=started_at,
            )
            .on_conflict_do_nothing(index_elements=["period_start", "period_end"])
            .returning(ReconciliationRunModel.id)
        )
        inserted_id = (await self._session.scalars(stmt)).first()
        lock_stmt = (
            select(ReconciliationRunModel)
            .where(
                ReconciliationRunModel.period_start == period_start,
                ReconciliationRunModel.period_end == period_end,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        row = (await self._session.scalars(lock_stmt)).first()
        assert row is not None
        return row, inserted_id is not None

    async def get_reconciliation_run_by_id(
        self, run_id: UUID, *, for_update: bool = False
    ) -> ReconciliationRunModel | None:
        stmt = select(ReconciliationRunModel).where(ReconciliationRunModel.id == run_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_reconciliation_runs(
        self,
        *,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ReconciliationRunModel], int]:
        base = select(ReconciliationRunModel)
        count_stmt = select(func.count(ReconciliationRunModel.id))
        if status is not None:
            base = base.where(ReconciliationRunModel.status == status)
            count_stmt = count_stmt.where(ReconciliationRunModel.status == status)
        total = int((await self._session.execute(count_stmt)).scalar_one())
        rows_stmt = (
            base.order_by(
                ReconciliationRunModel.period_start.desc(),
                ReconciliationRunModel.created_at.desc(),
                ReconciliationRunModel.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.scalars(rows_stmt)).all())
        return rows, total

    async def list_payments_for_reconciliation(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
        stripe_payment_intent_ids: list[str],
    ) -> list[tuple[PaymentModel, str, UUID]]:
        condition = (PaymentModel.created_at >= period_start) & (
            PaymentModel.created_at < period_end
        )
        if stripe_payment_intent_ids:
            condition = condition | PaymentModel.stripe_payment_intent_id.in_(
                stripe_payment_intent_ids
            )
        stmt = (
            select(PaymentModel, OrderModel.order_number, OrderModel.id)
            .join(OrderModel, OrderModel.id == PaymentModel.order_id)
            .where(condition)
            .order_by(PaymentModel.created_at.asc(), PaymentModel.id.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], str(row[1]), row[2]) for row in rows]

    async def list_refunds_for_reconciliation(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
        stripe_refund_ids: list[str],
        matched_refund_ids: list[UUID],
    ) -> list[tuple[RefundModel, str]]:
        condition = (RefundModel.created_at >= period_start) & (RefundModel.created_at < period_end)
        if stripe_refund_ids:
            condition = condition | RefundModel.stripe_refund_id.in_(stripe_refund_ids)
        if matched_refund_ids:
            condition = condition | RefundModel.id.in_(matched_refund_ids)
        stmt = (
            select(RefundModel, PaymentModel.stripe_payment_intent_id)
            .join(PaymentModel, PaymentModel.id == RefundModel.payment_id)
            .where(condition)
            .order_by(RefundModel.created_at.asc(), RefundModel.id.asc())
        )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], str(row[1])) for row in rows]

    async def sync_refund_request_on_refund_succeeded(
        self,
        *,
        refund_id: UUID,
        now: datetime,
    ) -> UUID | None:
        from app.modules.returns_refunds.models import RefundRequestModel, RefundRequestStatus

        stmt = (
            select(RefundRequestModel)
            .where(
                RefundRequestModel.refund_id == refund_id,
                RefundRequestModel.status == RefundRequestStatus.APPROVED.value,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        req = (await self._session.scalars(stmt)).first()
        if req is None:
            return None
        req.status = RefundRequestStatus.REFUNDED.value
        req.version += 1
        req.updated_at = now
        return req.id
