import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.uow import UnitOfWork
from app.modules.notifications.dispatchers import (
    EmailDispatcher,
    OutboxDispatchError,
    PushDispatcher,
    render_outbox_email,
)
from app.modules.notifications.models import OutboxJobModel
from app.modules.notifications.repository import (
    DeviceTokenRepository,
    OutboxWorkerRepository,
    SqlAlchemyDeviceTokenRepository,
    SqlAlchemyOutboxRepository,
)
from app.modules.notifications.schemas import (
    DeviceTokenResponse,
    OutboxHealthMetrics,
    OutboxJobStatus,
    OutboxJobType,
    OutboxReapResult,
    OutboxTickResult,
    RegisterDeviceTokenRequest,
)

logger = logging.getLogger(__name__)

_MAX_JITTER_SECONDS = 5.0


def calculate_retry_delay_seconds(
    attempts: int,
    *,
    base_seconds: float = 15.0,
    jitter_seconds: float | None = None,
) -> timedelta:
    """Compute exponential backoff delay: 15s * 2^(attempts - 1) + bounded jitter."""
    exponent = max(0, attempts - 1)
    base_delay = base_seconds * (2**exponent)
    if jitter_seconds is None:
        max_jitter = min(_MAX_JITTER_SECONDS, 0.2 * base_delay)
        jitter = random.uniform(0.0, max_jitter)
    else:
        jitter = max(0.0, jitter_seconds)
    return timedelta(seconds=base_delay + jitter)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class DeviceNotificationService:
    """Application service for registering and deregistering FCM device tokens."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        device_repo_factory: Callable[[AsyncSession], DeviceTokenRepository] = (
            SqlAlchemyDeviceTokenRepository
        ),
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._device_repo_factory = device_repo_factory
        self._now_fn = now_fn

    async def register_device(
        self,
        user_id: UUID,
        payload: RegisterDeviceTokenRequest,
    ) -> DeviceTokenResponse:
        """Upsert an active FCM device token for the authenticated user."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._device_repo_factory(uow.session)
            record = await repo.upsert_token(
                user_id=user_id,
                platform=payload.platform.value,
                fcm_token=payload.fcm_token,
                now=now,
            )
            await uow.commit()
            return DeviceTokenResponse.model_validate(record)

    async def deregister_device(self, user_id: UUID, fcm_token: str) -> None:
        """Deactivate a device token belonging to the authenticated user (IDOR-safe)."""
        cleaned = fcm_token.strip()
        if not cleaned:
            return
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._device_repo_factory(uow.session)
            await repo.deactivate_user_token(user_id=user_id, fcm_token=cleaned, now=now)
            await uow.commit()


class OutboxProcessorService:
    """Reliable transactional outbox worker service with leases, retries, DLQ, and reaping."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        email_dispatcher: EmailDispatcher,
        push_dispatcher: PushDispatcher,
        outbox_encryption_key: str,
        outbox_repo_factory: Callable[[AsyncSession], OutboxWorkerRepository] = (
            SqlAlchemyOutboxRepository
        ),
        device_repo_factory: Callable[[AsyncSession], DeviceTokenRepository] = (
            SqlAlchemyDeviceTokenRepository
        ),
        stale_payment_recovery_fn: Callable[[], Awaitable[Any]] | None = None,
        stripe_reconciliation_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        now_fn: Callable[[], datetime] = _utc_now,
        jitter_fn: Callable[[float], float] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._outbox_repo_factory = outbox_repo_factory
        self._device_repo_factory = device_repo_factory
        self._email_dispatcher = email_dispatcher
        self._push_dispatcher = push_dispatcher
        self._outbox_encryption_key = outbox_encryption_key
        self._stale_payment_recovery_fn = stale_payment_recovery_fn
        self._stripe_reconciliation_fn = stripe_reconciliation_fn
        self._now_fn = now_fn
        self._jitter_fn = jitter_fn

    async def process_next_batch(
        self,
        *,
        worker_id: str,
        batch_size: int = 10,
        lease_ttl_seconds: int = 120,
        execution_timeout_seconds: float = 30.0,
        stop_event: asyncio.Event | None = None,
    ) -> OutboxTickResult:
        """Claim a batch of due outbox jobs with SKIP LOCKED and dispatch them safely."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            claimed_jobs = await repo.claim_pending_jobs(
                worker_id=worker_id,
                now=now,
                batch_size=batch_size,
                lease_ttl_seconds=lease_ttl_seconds,
            )
            await uow.commit()

        if not claimed_jobs:
            return OutboxTickResult()

        sent = 0
        retried = 0
        dead_lettered = 0
        skipped_stale_lock = 0

        for job in claimed_jobs:
            if stop_event is not None and stop_event.is_set():
                logger.info(
                    "outbox.batch.interrupted_for_shutdown",
                    extra={"worker_id": worker_id, "job_id": str(job.id)},
                )
                break
            try:
                await asyncio.wait_for(
                    self._execute_job(job),
                    timeout=execution_timeout_seconds,
                )
            except TimeoutError:
                outcome = await self._record_failure(
                    job,
                    worker_id=worker_id,
                    error_message=(
                        f"Outbox job execution timed out after {execution_timeout_seconds}s."
                    ),
                )
            except OutboxDispatchError as exc:
                outcome = await self._record_failure(
                    job,
                    worker_id=worker_id,
                    error_message=str(exc),
                )
            except Exception as exc:  # pragma: no cover - defensive fallback
                logger.exception("outbox.job.unexpected_error", extra={"job_id": str(job.id)})
                outcome = await self._record_failure(
                    job,
                    worker_id=worker_id,
                    error_message=f"Unexpected error: {exc}",
                )
            else:
                outcome = await self._record_success(job.id, worker_id=worker_id)

            if outcome == "SENT":
                sent += 1
            elif outcome == "RETRIED":
                retried += 1
            elif outcome == "DEAD_LETTER":
                dead_lettered += 1
            else:
                skipped_stale_lock += 1

        return OutboxTickResult(
            claimed=len(claimed_jobs),
            sent=sent,
            retried=retried,
            dead_lettered=dead_lettered,
            skipped_stale_lock=skipped_stale_lock,
        )

    async def reap_stuck_leases(self, *, limit: int = 100) -> OutboxReapResult:
        """Reclaim PROCESSING jobs whose leases have expired (or move exhausted jobs to DLQ)."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            result = await repo.reap_expired_leases(now=now, limit=limit)
            await uow.commit()

        if result.reclaimed_to_pending or result.moved_to_dead_letter:
            logger.warning(
                "outbox.leases.reaped",
                extra={
                    "reclaimed_to_pending": result.reclaimed_to_pending,
                    "moved_to_dead_letter": result.moved_to_dead_letter,
                },
            )
        return result

    async def get_health_metrics(self) -> OutboxHealthMetrics:
        """Inspect queue depth, dead letters, and expired-lease count."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            metrics = await repo.get_health_metrics(now=now)
            await uow.commit()
        if metrics.dead_letter > 0 or metrics.stuck_processing > 0:
            logger.warning(
                "outbox.health.attention_needed",
                extra={
                    "dead_letter": metrics.dead_letter,
                    "stuck_processing": metrics.stuck_processing,
                    "pending": metrics.pending,
                },
            )
        return metrics

    async def schedule_periodic_stale_payment_recovery(
        self,
        *,
        interval_seconds: int = 60,
    ) -> bool:
        """Enqueue a time-bucketed RECOVER_STALE_PAYMENTS job idempotently."""
        now = self._now_fn()
        bucket = int(now.timestamp()) // max(1, interval_seconds)
        job = OutboxJobModel(
            id=uuid4(),
            job_type=OutboxJobType.RECOVER_STALE_PAYMENTS.value,
            dedupe_key=f"recover_stale_payments:{bucket}",
            payload={"scheduled_at": now.isoformat(), "bucket": bucket},
            status=OutboxJobStatus.PENDING.value,
            attempts=0,
            max_attempts=5,
            next_retry_at=now,
            created_at=now,
        )
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            inserted = await repo.enqueue_idempotent(job)
            await uow.commit()
            return inserted

    async def schedule_daily_stripe_reconciliation(self) -> bool:
        """Enqueue an idempotent RECONCILE_STRIPE job for the prior completed UTC day."""
        now = self._now_fn()
        today_midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        period_start = today_midnight - timedelta(days=1)
        period_end = today_midnight
        job = OutboxJobModel(
            id=uuid4(),
            job_type=OutboxJobType.RECONCILE_STRIPE.value,
            dedupe_key=f"reconcile_stripe:{period_start.date().isoformat()}",
            payload={
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
                "scheduled_at": now.isoformat(),
            },
            status=OutboxJobStatus.PENDING.value,
            attempts=0,
            max_attempts=5,
            next_retry_at=now,
            created_at=now,
        )
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            inserted = await repo.enqueue_idempotent(job)
            await uow.commit()
            return inserted

    async def _execute_job(self, job: OutboxJobModel) -> None:
        if job.job_type in (
            OutboxJobType.SEND_EMAIL.value,
            OutboxJobType.EMAIL_PASSWORD_RESET.value,
        ):
            await self._execute_email_job(job)
            return

        if job.job_type == OutboxJobType.SEND_PUSH.value:
            await self._execute_push_job(job)
            return

        if job.job_type == OutboxJobType.RECOVER_STALE_PAYMENTS.value:
            if self._stale_payment_recovery_fn is None:
                raise OutboxDispatchError(
                    "Stale payment recovery handler is not configured.", permanent=True
                )
            await self._stale_payment_recovery_fn()
            return

        if job.job_type == OutboxJobType.RECONCILE_STRIPE.value:
            if self._stripe_reconciliation_fn is None:
                raise OutboxDispatchError(
                    "Stripe reconciliation handler is not configured.", permanent=True
                )
            await self._stripe_reconciliation_fn(dict(job.payload))
            return

        raise OutboxDispatchError(f"Unsupported outbox job_type '{job.job_type}'.", permanent=True)

    async def _execute_email_job(self, job: OutboxJobModel) -> None:
        recipient = await self._resolve_email_recipient(job.payload)
        if recipient is None:
            logger.info("outbox.email.skipped_undeliverable", extra={"job_id": str(job.id)})
            return
        rendered = render_outbox_email(
            job.job_type,
            job.payload,
            outbox_encryption_key=self._outbox_encryption_key,
        )
        await self._email_dispatcher.send_email(
            to_email=recipient,
            subject=rendered.subject,
            body_text=rendered.body_text,
            body_html=rendered.body_html,
        )

    async def _execute_push_job(self, job: OutboxJobModel) -> None:
        tokens = await self._resolve_active_push_tokens(job.payload)
        if not tokens:
            return
        title = str(job.payload.get("title") or "Store Update")
        body = str(job.payload.get("body") or "")
        raw_data = job.payload.get("data")
        data: dict[str, str] = (
            {str(k): str(v) for k, v in raw_data.items()} if isinstance(raw_data, dict) else {}
        )
        invalid_tokens = await self._push_dispatcher.send_push(
            tokens=tokens,
            title=title,
            body=body,
            data=data,
        )
        if invalid_tokens:
            now = self._now_fn()
            async with self._uow_factory() as uow:
                device_repo = self._device_repo_factory(uow.session)
                await device_repo.deactivate_tokens(invalid_tokens, now=now)
                await uow.commit()

    async def _resolve_email_recipient(self, payload: dict[str, Any]) -> str | None:
        explicit = payload.get("to_email") or payload.get("email")
        if isinstance(explicit, str) and explicit.strip():
            cleaned = explicit.strip()
            if cleaned.endswith("@anonymized.local"):
                return None
            return cleaned

        customer_id = _parse_uuid(payload.get("customer_id"))
        user_id = _parse_uuid(payload.get("user_id"))
        if customer_id is None and user_id is None:
            raise OutboxDispatchError("Email outbox job is missing recipient identifier.")

        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            resolved = (
                await repo.get_customer_email(customer_id)
                if customer_id is not None
                else await repo.get_user_email(user_id)  # type: ignore[arg-type]
            )
            await uow.commit()

        if resolved is None:
            return None
        email, deliverable = resolved
        return email if deliverable else None

    async def _resolve_active_push_tokens(self, payload: dict[str, Any]) -> list[str]:
        explicit = payload.get("fcm_tokens")
        if isinstance(explicit, list) and explicit:
            return [str(t) for t in explicit if isinstance(t, str) and t.strip()]

        user_id = _parse_uuid(payload.get("user_id"))
        customer_id = _parse_uuid(payload.get("customer_id"))
        if user_id is None and customer_id is None:
            return []

        async with self._uow_factory() as uow:
            device_repo = self._device_repo_factory(uow.session)
            rows = (
                await device_repo.list_active_tokens_for_user(user_id)
                if user_id is not None
                else await device_repo.list_active_tokens_for_customer(customer_id)  # type: ignore[arg-type]
            )
            await uow.commit()
        return [row.fcm_token for row in rows]

    async def _record_success(self, job_id: UUID, *, worker_id: str) -> str:
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            updated = await repo.mark_sent(job_id, worker_id=worker_id)
            await uow.commit()
        return "SENT" if updated else "STALE_LOCK"

    async def _record_failure(
        self,
        job: OutboxJobModel,
        *,
        worker_id: str,
        error_message: str,
    ) -> str:
        now = self._now_fn()
        attempt_number = job.attempts + 1
        base_delay = 15.0 * (2 ** max(0, attempt_number - 1))
        jitter = self._jitter_fn(base_delay) if self._jitter_fn is not None else None
        delay = calculate_retry_delay_seconds(attempt_number, jitter_seconds=jitter)
        next_retry_at = now + delay
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            outcome = await repo.mark_failed_attempt(
                job.id,
                worker_id=worker_id,
                now=now,
                next_retry_at=next_retry_at,
                error_message=error_message,
            )
            await uow.commit()
        if outcome == "DEAD_LETTER":
            logger.error(
                "outbox.job.dead_lettered",
                extra={"job_id": str(job.id), "job_type": job.job_type, "attempts": attempt_number},
            )
        return outcome


def _parse_uuid(raw: object) -> UUID | None:
    if isinstance(raw, UUID):
        return raw
    if isinstance(raw, str):
        try:
            return UUID(raw)
        except ValueError:
            return None
    return None
