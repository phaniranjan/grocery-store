from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy import CursorResult, case, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import UserModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.notifications.models import DeviceTokenModel, OutboxJobModel
from app.modules.notifications.schemas import (
    OutboxHealthMetrics,
    OutboxJobStatus,
    OutboxReapResult,
)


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
        self._session.add(job)
        await self._session.flush()
        return job

    async def enqueue_idempotent(self, job: OutboxJobModel) -> bool:
        """Insert an outbox job ignoring duplicate dedupe_key conflicts."""
        stmt = (
            pg_insert(OutboxJobModel)
            .values(
                id=job.id,
                job_type=job.job_type,
                dedupe_key=job.dedupe_key,
                payload=job.payload,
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
            else:
                job.status = OutboxJobStatus.PENDING.value
                job.next_retry_at = now
                job.last_error = "Worker lease expired; reclaimed for retry."
                reclaimed += 1
        if stuck_jobs:
            await self._session.flush()
        return OutboxReapResult(
            reclaimed_to_pending=reclaimed,
            moved_to_dead_letter=dead_lettered,
        )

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
        return OutboxHealthMetrics(
            pending=int(row[0]),
            processing=int(row[1]),
            sent=int(row[2]),
            dead_letter=int(row[3]),
            stuck_processing=int(row[4]),
        )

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
