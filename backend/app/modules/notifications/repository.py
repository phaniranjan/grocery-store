from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy import CursorResult, case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import enrich_outbox_payload_with_correlation, redact_sensitive_text
from app.modules.audit.models import AuditLogModel
from app.modules.auth.models import UserModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.notifications.models import (
    CustomerNotificationPreferenceModel,
    DeviceTokenModel,
    MarketingConsentHistoryModel,
    NotificationChannel,
    NotificationDeliveryAttemptModel,
    NotificationModel,
    NotificationStatus,
    OutboxJobModel,
    WorkerHeartbeatModel,
)
from app.modules.notifications.schemas import (
    OutboxHealthMetrics,
    OutboxJobStatus,
    OutboxReapResult,
)
from app.modules.orders.models import OrderModel


class OutboxRepository(Protocol):
    """Persistence contract for enqueueing transactional outbox jobs."""

    async def add_job(self, job: OutboxJobModel) -> OutboxJobModel: ...


class OutboxWorkerRepository(OutboxRepository, Protocol):
    """Extended persistence contract for outbox worker claim, retry, reaping, and metrics."""

    async def enqueue_idempotent(self, job: OutboxJobModel) -> bool: ...

    async def claim_pending_jobs(
        self,
        *,
        worker_id: str,
        now: datetime,
        batch_size: int,
        lease_ttl_seconds: int,
    ) -> list[OutboxJobModel]: ...

    async def mark_sent(self, job_id: UUID, *, worker_id: str) -> bool: ...

    async def mark_failed_attempt(
        self,
        job_id: UUID,
        *,
        worker_id: str,
        now: datetime,
        next_retry_at: datetime,
        error_message: str,
    ) -> Literal["RETRIED", "DEAD_LETTER", "STALE_LOCK"]: ...

    async def reap_expired_leases(self, *, now: datetime, limit: int = 100) -> OutboxReapResult: ...

    async def get_health_metrics(self, *, now: datetime) -> OutboxHealthMetrics: ...

    async def get_customer_email(self, customer_id: UUID) -> tuple[str, bool] | None: ...

    async def get_user_email(self, user_id: UUID) -> tuple[str, bool] | None: ...


class WorkerHeartbeatRepository(Protocol):
    """Focused contract for persisted worker heartbeats and queue progress checks."""

    async def upsert_worker_heartbeat(
        self,
        *,
        worker_id: str,
        worker_type: str,
        status: str,
        current_operation: str | None,
        last_heartbeat_at: datetime,
        last_started_at: datetime,
        last_success_at: datetime | None = None,
        last_progress_at: datetime | None = None,
        last_operation: str | None = None,
        last_error: str | None = None,
        clear_last_error: bool = False,
        consecutive_failures: int = 0,
        processed_delta: int = 0,
        retry_delta: int = 0,
        failed_delta: int = 0,
        last_duration_ms: float | None = None,
    ) -> None: ...

    async def list_worker_heartbeats(
        self, *, worker_type: str | None = None
    ) -> list[WorkerHeartbeatModel]: ...

    async def has_due_pending_outbox_jobs(self, *, now: datetime) -> bool: ...


class CustomerNotificationRepository(Protocol):
    """Persistence contract for preferences, consent history, notification records, and attempts."""

    async def get_customer_profile_by_user_id(
        self, user_id: UUID, *, for_update: bool = False
    ) -> CustomerProfileModel | None: ...

    async def get_customer_profile_by_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> CustomerProfileModel | None: ...

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None: ...

    async def order_exists(self, order_id: UUID) -> bool: ...

    async def get_preference_by_customer_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> CustomerNotificationPreferenceModel | None: ...

    async def ensure_preference(
        self,
        customer_id: UUID,
        *,
        now: datetime,
        default_marketing_consent: bool = False,
        for_update: bool = False,
    ) -> CustomerNotificationPreferenceModel: ...

    async def list_consent_history(
        self, customer_id: UUID, *, limit: int = 25
    ) -> list[MarketingConsentHistoryModel]: ...

    async def add_consent_history(
        self, entry: MarketingConsentHistoryModel
    ) -> MarketingConsentHistoryModel: ...

    async def add_audit_log(self, entry: AuditLogModel) -> None: ...

    async def get_or_create_notification_for_outbox(
        self,
        *,
        idempotency_key: str,
        notification: NotificationModel,
    ) -> NotificationModel: ...

    async def get_notification_by_id(
        self, notification_id: UUID, *, for_update: bool = False
    ) -> NotificationModel | None: ...

    async def get_notification_by_outbox_job_id(
        self, outbox_job_id: UUID, *, for_update: bool = False
    ) -> NotificationModel | None: ...

    async def add_delivery_attempt(
        self, attempt: NotificationDeliveryAttemptModel
    ) -> NotificationDeliveryAttemptModel: ...

    async def list_delivery_attempts(
        self, notification_id: UUID
    ) -> list[NotificationDeliveryAttemptModel]: ...

    async def list_notifications_for_customer(
        self,
        customer_id: UUID,
        *,
        category: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[NotificationModel], int]: ...

    async def list_admin_notifications(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        event_type: str | None = None,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[NotificationModel], int, dict[str, int]]: ...

    async def get_outbox_job_by_id(
        self, job_id: UUID, *, for_update: bool = False
    ) -> OutboxJobModel | None: ...

    async def enqueue_outbox_job(self, job: OutboxJobModel) -> bool: ...

    async def mark_dead_letter_for_outbox_job(
        self, outbox_job_id: UUID, *, now: datetime, reason: str
    ) -> None: ...


class DeviceTokenRepository(Protocol):
    """Persistence contract for customer/staff FCM device tokens."""

    async def upsert_token(
        self,
        *,
        user_id: UUID,
        platform: str,
        fcm_token: str,
        now: datetime,
    ) -> DeviceTokenModel: ...

    async def deactivate_user_token(
        self, *, user_id: UUID, fcm_token: str, now: datetime
    ) -> bool: ...

    async def deactivate_tokens(self, fcm_tokens: Sequence[str], *, now: datetime) -> int: ...

    async def list_active_tokens_for_user(self, user_id: UUID) -> list[DeviceTokenModel]: ...

    async def list_active_tokens_for_customer(
        self, customer_id: UUID
    ) -> list[DeviceTokenModel]: ...


class SqlAlchemyOutboxRepository:
    """Async SQLAlchemy repository for enqueueing and processing transactional outbox jobs."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_job(self, job: OutboxJobModel) -> OutboxJobModel:
        if isinstance(job.payload, dict):
            job.payload = enrich_outbox_payload_with_correlation(job.payload)
        self._session.add(job)
        await self._session.flush()
        return job

    async def enqueue_idempotent(self, job: OutboxJobModel) -> bool:
        """Insert an outbox job ignoring duplicate dedupe_key conflicts."""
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
                status=job.status or OutboxJobStatus.PENDING.value,
                attempts=job.attempts if job.attempts is not None else 0,
                max_attempts=job.max_attempts if job.max_attempts is not None else 5,
                next_retry_at=job.next_retry_at,
                created_at=job.created_at,
            )
            .on_conflict_do_nothing(index_elements=["dedupe_key"])
            .returning(OutboxJobModel.id)
        )
        res = await self._session.execute(stmt)
        return res.scalar_one_or_none() is not None

    async def claim_pending_jobs(
        self,
        *,
        worker_id: str,
        now: datetime,
        batch_size: int,
        lease_ttl_seconds: int,
    ) -> list[OutboxJobModel]:
        """Atomically claim due PENDING outbox jobs using FOR UPDATE SKIP LOCKED."""
        stmt = (
            select(OutboxJobModel)
            .where(
                OutboxJobModel.status == OutboxJobStatus.PENDING.value,
                OutboxJobModel.next_retry_at <= now,
                OutboxJobModel.attempts < OutboxJobModel.max_attempts,
            )
            .order_by(
                OutboxJobModel.next_retry_at.asc(),
                OutboxJobModel.created_at.asc(),
                OutboxJobModel.id.asc(),
            )
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
        jobs = list((await self._session.scalars(stmt)).all())
        lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)
        for job in jobs:
            job.status = OutboxJobStatus.PROCESSING.value
            job.locked_by = worker_id
            job.locked_at = now
            job.lease_expires_at = lease_expires_at
        if jobs:
            await self._session.flush()
        return jobs

    async def mark_sent(self, job_id: UUID, *, worker_id: str) -> bool:
        """Mark a currently leased PROCESSING job as SENT iff still owned by worker_id."""
        stmt = (
            update(OutboxJobModel)
            .where(
                OutboxJobModel.id == job_id,
                OutboxJobModel.status == OutboxJobStatus.PROCESSING.value,
                OutboxJobModel.locked_by == worker_id,
            )
            .values(
                status=OutboxJobStatus.SENT.value,
                attempts=OutboxJobModel.attempts + 1,
                locked_by=None,
                locked_at=None,
                lease_expires_at=None,
                last_error=None,
            )
        )
        result = await self._session.execute(stmt)
        rowcount = result.rowcount if isinstance(result, CursorResult) else 0
        return rowcount > 0

    async def mark_failed_attempt(
        self,
        job_id: UUID,
        *,
        worker_id: str,
        now: datetime,
        next_retry_at: datetime,
        error_message: str,
    ) -> Literal["RETRIED", "DEAD_LETTER", "STALE_LOCK"]:
        """Transition a failed PROCESSING job to PENDING retry or DEAD_LETTER."""
        stmt = (
            select(OutboxJobModel)
            .where(
                OutboxJobModel.id == job_id,
                OutboxJobModel.status == OutboxJobStatus.PROCESSING.value,
                OutboxJobModel.locked_by == worker_id,
            )
            .with_for_update()
        )
        job = await self._session.scalar(stmt)
        if job is None:
            return "STALE_LOCK"

        job.attempts += 1
        job.last_error = error_message[:2000]
        job.locked_by = None
        job.locked_at = None
        job.lease_expires_at = None
        if job.attempts >= job.max_attempts:
            job.status = OutboxJobStatus.DEAD_LETTER.value
            job.dead_lettered_at = now
            await self._sync_notification_dead_letter(
                [job.id], now=now, error_message=job.last_error
            )
            await self._session.flush()
            return "DEAD_LETTER"

        job.status = OutboxJobStatus.PENDING.value
        job.next_retry_at = next_retry_at
        await self._session.flush()
        return "RETRIED"

    async def reap_expired_leases(self, *, now: datetime, limit: int = 100) -> OutboxReapResult:
        """Reclaim stuck PROCESSING jobs whose lease expired (or dead-letter if exhausted)."""
        stmt = (
            select(OutboxJobModel)
            .where(
                OutboxJobModel.status == OutboxJobStatus.PROCESSING.value,
                OutboxJobModel.lease_expires_at <= now,
            )
            .order_by(OutboxJobModel.lease_expires_at.asc(), OutboxJobModel.id.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        stuck_jobs = list((await self._session.scalars(stmt)).all())
        reclaimed = 0
        dead_lettered = 0
        dead_letter_ids: list[UUID] = []
        for job in stuck_jobs:
            job.attempts += 1
            job.locked_by = None
            job.locked_at = None
            job.lease_expires_at = None
            if job.attempts >= job.max_attempts:
                job.status = OutboxJobStatus.DEAD_LETTER.value
                job.dead_lettered_at = now
                job.last_error = job.last_error or "Worker lease expired after max attempts."
                dead_lettered += 1
                dead_letter_ids.append(job.id)
            else:
                job.status = OutboxJobStatus.PENDING.value
                job.next_retry_at = now
                job.last_error = "Worker lease expired; reclaimed for retry."
                reclaimed += 1
        if dead_letter_ids:
            await self._sync_notification_dead_letter(
                dead_letter_ids,
                now=now,
                error_message="Worker lease expired after max attempts.",
            )
        if stuck_jobs:
            await self._session.flush()
        return OutboxReapResult(
            reclaimed_to_pending=reclaimed,
            moved_to_dead_letter=dead_lettered,
        )

    async def _sync_notification_dead_letter(
        self,
        job_ids: list[UUID],
        *,
        now: datetime,
        error_message: str,
    ) -> None:
        if not job_ids:
            return
        stmt = (
            update(NotificationModel)
            .where(
                NotificationModel.outbox_job_id.in_(job_ids),
                NotificationModel.status.in_(
                    [NotificationStatus.PENDING.value, NotificationStatus.FAILED.value]
                ),
            )
            .values(
                status=NotificationStatus.DEAD_LETTER.value,
                last_error=error_message[:2000],
                failed_at=now,
                updated_at=now,
            )
        )
        await self._session.execute(stmt)

    async def get_health_metrics(self, *, now: datetime) -> OutboxHealthMetrics:
        """Return aggregate status counts and expired-lease count for monitoring."""
        stmt = select(
            func.coalesce(
                func.sum(
                    case((OutboxJobModel.status == OutboxJobStatus.PENDING.value, 1), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((OutboxJobModel.status == OutboxJobStatus.PROCESSING.value, 1), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(case((OutboxJobModel.status == OutboxJobStatus.SENT.value, 1), else_=0)),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((OutboxJobModel.status == OutboxJobStatus.DEAD_LETTER.value, 1), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (OutboxJobModel.status == OutboxJobStatus.PROCESSING.value)
                            & (OutboxJobModel.lease_expires_at <= now),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
        )
        row = (await self._session.execute(stmt)).one()
        oldest_pending_created_at = await self._session.scalar(
            select(func.min(OutboxJobModel.created_at)).where(
                OutboxJobModel.status == OutboxJobStatus.PENDING.value
            )
        )
        last_success_at = await self._session.scalar(
            select(func.max(WorkerHeartbeatModel.last_success_at))
        )
        oldest_pending_age_seconds: float | None = None
        if isinstance(oldest_pending_created_at, datetime):
            oldest_pending_age_seconds = round(
                max(0.0, (now - oldest_pending_created_at).total_seconds()), 2
            )

        return OutboxHealthMetrics(
            pending=int(row[0]),
            processing=int(row[1]),
            sent=int(row[2]),
            dead_letter=int(row[3]),
            stuck_processing=int(row[4]),
            oldest_pending_created_at=(
                oldest_pending_created_at
                if isinstance(oldest_pending_created_at, datetime)
                else None
            ),
            oldest_pending_age_seconds=oldest_pending_age_seconds,
            last_success_at=last_success_at if isinstance(last_success_at, datetime) else None,
        )

    async def list_recent_dead_letter_jobs(self, *, limit: int = 20) -> list[OutboxJobModel]:
        stmt = (
            select(OutboxJobModel)
            .where(OutboxJobModel.status == OutboxJobStatus.DEAD_LETTER.value)
            .order_by(
                OutboxJobModel.dead_lettered_at.desc().nulls_last(),
                OutboxJobModel.created_at.desc(),
            )
            .limit(max(1, min(limit, 100)))
        )
        return list((await self._session.scalars(stmt)).all())

    async def upsert_worker_heartbeat(
        self,
        *,
        worker_id: str,
        worker_type: str,
        status: str,
        current_operation: str | None,
        last_heartbeat_at: datetime,
        last_started_at: datetime,
        last_success_at: datetime | None = None,
        last_progress_at: datetime | None = None,
        last_operation: str | None = None,
        last_error: str | None = None,
        clear_last_error: bool = False,
        consecutive_failures: int = 0,
        processed_delta: int = 0,
        retry_delta: int = 0,
        failed_delta: int = 0,
        last_duration_ms: float | None = None,
    ) -> None:
        safe_error = redact_sensitive_text(last_error)[:500] if last_error is not None else None
        insert_stmt = pg_insert(WorkerHeartbeatModel).values(
            worker_id=worker_id[:100],
            worker_type=worker_type[:64],
            status=status,
            current_operation=current_operation[:128] if current_operation else None,
            last_heartbeat_at=last_heartbeat_at,
            last_started_at=last_started_at,
            last_success_at=last_success_at,
            last_progress_at=last_progress_at,
            last_operation=last_operation[:128] if last_operation else None,
            last_error=safe_error,
            consecutive_failures=max(0, consecutive_failures),
            processed_count=max(0, processed_delta),
            retry_count=max(0, retry_delta),
            failed_count=max(0, failed_delta),
            last_duration_ms=last_duration_ms,
            updated_at=last_heartbeat_at,
        )
        excluded = insert_stmt.excluded
        update_values: dict[str, object] = {
            "worker_type": excluded.worker_type,
            "status": excluded.status,
            "current_operation": excluded.current_operation,
            "last_heartbeat_at": excluded.last_heartbeat_at,
            "last_started_at": excluded.last_started_at,
            "last_success_at": func.coalesce(
                excluded.last_success_at, WorkerHeartbeatModel.last_success_at
            ),
            "last_progress_at": func.coalesce(
                excluded.last_progress_at, WorkerHeartbeatModel.last_progress_at
            ),
            "last_operation": func.coalesce(
                excluded.last_operation, WorkerHeartbeatModel.last_operation
            ),
            "consecutive_failures": excluded.consecutive_failures,
            "processed_count": WorkerHeartbeatModel.processed_count + max(0, processed_delta),
            "retry_count": WorkerHeartbeatModel.retry_count + max(0, retry_delta),
            "failed_count": WorkerHeartbeatModel.failed_count + max(0, failed_delta),
            "last_duration_ms": func.coalesce(
                excluded.last_duration_ms, WorkerHeartbeatModel.last_duration_ms
            ),
            "updated_at": excluded.updated_at,
        }
        if clear_last_error:
            update_values["last_error"] = None
        elif safe_error is not None:
            update_values["last_error"] = safe_error

        stmt = insert_stmt.on_conflict_do_update(
            index_elements=[WorkerHeartbeatModel.worker_id],
            set_=update_values,
        )
        await self._session.execute(stmt)

    async def list_worker_heartbeats(
        self, *, worker_type: str | None = None
    ) -> list[WorkerHeartbeatModel]:
        stmt = select(WorkerHeartbeatModel)
        if worker_type is not None:
            stmt = stmt.where(WorkerHeartbeatModel.worker_type == worker_type)
        stmt = stmt.order_by(WorkerHeartbeatModel.last_heartbeat_at.desc())
        return list((await self._session.scalars(stmt)).all())

    async def has_due_pending_outbox_jobs(self, *, now: datetime) -> bool:
        stmt = (
            select(OutboxJobModel.id)
            .where(
                OutboxJobModel.status == OutboxJobStatus.PENDING.value,
                OutboxJobModel.next_retry_at <= now,
            )
            .limit(1)
        )
        return (await self._session.scalars(stmt)).first() is not None

    async def get_customer_email(self, customer_id: UUID) -> tuple[str, bool] | None:
        """Resolve (email, is_deliverable) for a CustomerProfileModel id."""
        stmt = (
            select(
                UserModel.email,
                UserModel.is_active,
                CustomerProfileModel.anonymized_at,
            )
            .join(CustomerProfileModel, CustomerProfileModel.user_id == UserModel.id)
            .where(CustomerProfileModel.id == customer_id)
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        email, is_active, anonymized_at = row
        return str(email), bool(is_active and anonymized_at is None)

    async def get_user_email(self, user_id: UUID) -> tuple[str, bool] | None:
        """Resolve (email, is_active) for a UserModel id."""
        stmt = select(UserModel.email, UserModel.is_active).where(UserModel.id == user_id)
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            return None
        email, is_active = row
        return str(email), bool(is_active and not str(email).endswith("@anonymized.local"))


class SqlAlchemyCustomerNotificationRepository:
    """Async SQLAlchemy repository for customer preferences, consent history, and notifications."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_customer_profile_by_user_id(
        self, user_id: UUID, *, for_update: bool = False
    ) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.user_id == user_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def get_customer_profile_by_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.id == customer_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None:
        stmt = select(UserModel).where(UserModel.id == user_id)
        return (await self._session.scalars(stmt)).first()

    async def order_exists(self, order_id: UUID) -> bool:
        stmt = select(OrderModel.id).where(OrderModel.id == order_id)
        return (await self._session.scalar(stmt)) is not None

    async def get_preference_by_customer_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> CustomerNotificationPreferenceModel | None:
        stmt = select(CustomerNotificationPreferenceModel).where(
            CustomerNotificationPreferenceModel.customer_id == customer_id
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def ensure_preference(
        self,
        customer_id: UUID,
        *,
        now: datetime,
        default_marketing_consent: bool = False,
        for_update: bool = False,
    ) -> CustomerNotificationPreferenceModel:
        existing = await self.get_preference_by_customer_id(customer_id, for_update=for_update)
        if existing is not None:
            return existing

        dialect_name = self._session.bind.dialect.name if self._session.bind else ""
        if dialect_name == "postgresql":
            stmt = (
                pg_insert(CustomerNotificationPreferenceModel)
                .values(
                    customer_id=customer_id,
                    transactional_email_enabled=True,
                    marketing_email_consent=default_marketing_consent,
                    marketing_consent_granted_at=None,
                    marketing_consent_withdrawn_at=None,
                    marketing_consent_source=(
                        "LEGACY_PROFILE" if default_marketing_consent else None
                    ),
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[CustomerNotificationPreferenceModel.customer_id]
                )
            )
            await self._session.execute(stmt)
        else:
            self._session.add(
                CustomerNotificationPreferenceModel(
                    customer_id=customer_id,
                    transactional_email_enabled=True,
                    marketing_email_consent=default_marketing_consent,
                    marketing_consent_granted_at=None,
                    marketing_consent_withdrawn_at=None,
                    marketing_consent_source=(
                        "LEGACY_PROFILE" if default_marketing_consent else None
                    ),
                    created_at=now,
                    updated_at=now,
                )
            )
            await self._session.flush()

        resolved = await self.get_preference_by_customer_id(customer_id, for_update=for_update)
        assert resolved is not None
        return resolved

    async def list_consent_history(
        self, customer_id: UUID, *, limit: int = 25
    ) -> list[MarketingConsentHistoryModel]:
        stmt = (
            select(MarketingConsentHistoryModel)
            .where(MarketingConsentHistoryModel.customer_id == customer_id)
            .order_by(
                MarketingConsentHistoryModel.recorded_at.desc(),
                MarketingConsentHistoryModel.id.desc(),
            )
            .limit(limit)
        )
        return list((await self._session.scalars(stmt)).all())

    async def add_consent_history(
        self, entry: MarketingConsentHistoryModel
    ) -> MarketingConsentHistoryModel:
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def add_audit_log(self, entry: AuditLogModel) -> None:
        self._session.add(entry)

    async def get_or_create_notification_for_outbox(
        self,
        *,
        idempotency_key: str,
        notification: NotificationModel,
    ) -> NotificationModel:
        stmt = (
            select(NotificationModel)
            .where(NotificationModel.idempotency_key == idempotency_key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        existing = (await self._session.scalars(stmt)).first()
        if existing is not None:
            return existing

        dialect_name = self._session.bind.dialect.name if self._session.bind else ""
        if dialect_name == "postgresql":
            ins = (
                pg_insert(NotificationModel)
                .values(
                    id=notification.id,
                    customer_id=notification.customer_id,
                    user_id=notification.user_id,
                    outbox_job_id=notification.outbox_job_id,
                    category=notification.category,
                    channel=notification.channel or NotificationChannel.EMAIL.value,
                    event_type=notification.event_type,
                    idempotency_key=idempotency_key,
                    order_id=notification.order_id,
                    order_number=notification.order_number,
                    recipient_domain=notification.recipient_domain,
                    subject=notification.subject,
                    summary=notification.summary,
                    status=notification.status or NotificationStatus.PENDING.value,
                    skip_reason=notification.skip_reason,
                    attempts=notification.attempts or 0,
                    last_error=notification.last_error,
                    sent_at=notification.sent_at,
                    failed_at=notification.failed_at,
                    created_at=notification.created_at,
                    updated_at=notification.updated_at,
                )
                .on_conflict_do_nothing(index_elements=[NotificationModel.idempotency_key])
            )
            await self._session.execute(ins)
        else:
            self._session.add(notification)
            await self._session.flush()

        resolved = (await self._session.scalars(stmt)).first()
        assert resolved is not None
        return resolved

    async def get_notification_by_id(
        self, notification_id: UUID, *, for_update: bool = False
    ) -> NotificationModel | None:
        stmt = select(NotificationModel).where(NotificationModel.id == notification_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def get_notification_by_outbox_job_id(
        self, outbox_job_id: UUID, *, for_update: bool = False
    ) -> NotificationModel | None:
        stmt = select(NotificationModel).where(NotificationModel.outbox_job_id == outbox_job_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def add_delivery_attempt(
        self, attempt: NotificationDeliveryAttemptModel
    ) -> NotificationDeliveryAttemptModel:
        self._session.add(attempt)
        await self._session.flush()
        return attempt

    async def list_delivery_attempts(
        self, notification_id: UUID
    ) -> list[NotificationDeliveryAttemptModel]:
        stmt = (
            select(NotificationDeliveryAttemptModel)
            .where(NotificationDeliveryAttemptModel.notification_id == notification_id)
            .order_by(
                NotificationDeliveryAttemptModel.attempt_number.asc(),
                NotificationDeliveryAttemptModel.attempted_at.asc(),
            )
        )
        return list((await self._session.scalars(stmt)).all())

    async def list_notifications_for_customer(
        self,
        customer_id: UUID,
        *,
        category: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[NotificationModel], int]:
        filters = [NotificationModel.customer_id == customer_id]
        if category is not None:
            filters.append(NotificationModel.category == category)

        total = int(
            await self._session.scalar(select(func.count(NotificationModel.id)).where(*filters))
            or 0
        )
        rows = list(
            (
                await self._session.scalars(
                    select(NotificationModel)
                    .where(*filters)
                    .order_by(NotificationModel.created_at.desc(), NotificationModel.id.desc())
                    .limit(limit)
                    .offset(offset)
                )
            ).all()
        )
        return rows, total

    async def list_admin_notifications(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        event_type: str | None = None,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[NotificationModel], int, dict[str, int]]:
        filters = []
        if status is not None:
            filters.append(NotificationModel.status == status)
        if category is not None:
            filters.append(NotificationModel.category == category)
        if event_type is not None:
            filters.append(NotificationModel.event_type == event_type)
        if order_id is not None:
            filters.append(NotificationModel.order_id == order_id)
        if customer_id is not None:
            filters.append(NotificationModel.customer_id == customer_id)

        total = int(
            await self._session.scalar(select(func.count(NotificationModel.id)).where(*filters))
            or 0
        )
        rows = list(
            (
                await self._session.scalars(
                    select(NotificationModel)
                    .where(*filters)
                    .order_by(NotificationModel.created_at.desc(), NotificationModel.id.desc())
                    .limit(limit)
                    .offset(offset)
                )
            ).all()
        )
        counts_stmt = select(
            func.coalesce(
                func.sum(
                    case((NotificationModel.status == NotificationStatus.PENDING.value, 1), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((NotificationModel.status == NotificationStatus.SENT.value, 1), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((NotificationModel.status == NotificationStatus.FAILED.value, 1), else_=0)
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (NotificationModel.status == NotificationStatus.DEAD_LETTER.value, 1),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((NotificationModel.status == NotificationStatus.SKIPPED.value, 1), else_=0)
                ),
                0,
            ),
        )
        counts_row = (await self._session.execute(counts_stmt)).one()
        counts = {
            "PENDING": int(counts_row[0]),
            "SENT": int(counts_row[1]),
            "FAILED": int(counts_row[2]),
            "DEAD_LETTER": int(counts_row[3]),
            "SKIPPED": int(counts_row[4]),
        }
        return rows, total, counts

    async def get_outbox_job_by_id(
        self, job_id: UUID, *, for_update: bool = False
    ) -> OutboxJobModel | None:
        stmt = select(OutboxJobModel).where(OutboxJobModel.id == job_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def enqueue_outbox_job(self, job: OutboxJobModel) -> bool:
        return await SqlAlchemyOutboxRepository(self._session).enqueue_idempotent(job)

    async def mark_dead_letter_for_outbox_job(
        self, outbox_job_id: UUID, *, now: datetime, reason: str
    ) -> None:
        await SqlAlchemyOutboxRepository(self._session)._sync_notification_dead_letter(
            [outbox_job_id], now=now, error_message=reason
        )


class SqlAlchemyDeviceTokenRepository:
    """Async SQLAlchemy repository for FCM device token persistence."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def upsert_token(
        self,
        *,
        user_id: UUID,
        platform: str,
        fcm_token: str,
        now: datetime,
    ) -> DeviceTokenModel:
        """Register or refresh an FCM device token, reassigning ownership cleanly on conflict."""
        stmt = (
            pg_insert(DeviceTokenModel)
            .values(
                user_id=user_id,
                platform=platform,
                fcm_token=fcm_token,
                is_active=True,
                last_seen_at=now,
            )
            .on_conflict_do_update(
                index_elements=["fcm_token"],
                set_={
                    "user_id": user_id,
                    "platform": platform,
                    "is_active": True,
                    "last_seen_at": now,
                },
            )
            .returning(DeviceTokenModel)
        )
        record = await self._session.scalar(stmt)
        assert record is not None
        return record

    async def deactivate_user_token(self, *, user_id: UUID, fcm_token: str, now: datetime) -> bool:
        """Deactivate a specific token only if it belongs to user_id."""
        stmt = (
            update(DeviceTokenModel)
            .where(
                DeviceTokenModel.user_id == user_id,
                DeviceTokenModel.fcm_token == fcm_token,
                DeviceTokenModel.is_active.is_(True),
            )
            .values(is_active=False, last_seen_at=now)
        )
        result = await self._session.execute(stmt)
        rowcount = result.rowcount if isinstance(result, CursorResult) else 0
        return rowcount > 0

    async def deactivate_tokens(self, fcm_tokens: Sequence[str], *, now: datetime) -> int:
        """Deactivate unregistered/invalid FCM tokens returned by Firebase."""
        tokens = list({t for t in fcm_tokens if t})
        if not tokens:
            return 0
        stmt = (
            update(DeviceTokenModel)
            .where(DeviceTokenModel.fcm_token.in_(tokens), DeviceTokenModel.is_active.is_(True))
            .values(is_active=False, last_seen_at=now)
        )
        result = await self._session.execute(stmt)
        rowcount = result.rowcount if isinstance(result, CursorResult) else 0
        return rowcount

    async def list_active_tokens_for_user(self, user_id: UUID) -> list[DeviceTokenModel]:
        stmt = (
            select(DeviceTokenModel)
            .where(DeviceTokenModel.user_id == user_id, DeviceTokenModel.is_active.is_(True))
            .order_by(DeviceTokenModel.last_seen_at.desc(), DeviceTokenModel.id.asc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def list_active_tokens_for_customer(self, customer_id: UUID) -> list[DeviceTokenModel]:
        stmt = (
            select(DeviceTokenModel)
            .join(CustomerProfileModel, CustomerProfileModel.user_id == DeviceTokenModel.user_id)
            .where(
                CustomerProfileModel.id == customer_id,
                CustomerProfileModel.anonymized_at.is_(None),
                DeviceTokenModel.is_active.is_(True),
            )
            .order_by(DeviceTokenModel.last_seen_at.desc(), DeviceTokenModel.id.asc())
        )
        return list((await self._session.scalars(stmt)).all())
