import argparse
import asyncio
import contextlib
import inspect
import logging
import os
import signal
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.core.logging import configure_logging, redact_sensitive_text
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.auth.maintenance import purge_stale_rate_limit_events
from app.modules.catalogue.enrichment.maintenance import run_catalogue_enrichment_maintenance
from app.modules.catalogue.storage_factory import (
    build_media_storage_provider,
    validate_storage_capabilities,
)
from app.modules.checkout.dependencies import (
    build_payment_gateway,
    build_reconciliation_gateway,
)
from app.modules.notifications.dispatchers import (
    EmailDispatcher,
    FcmPushDispatcher,
    GoogleServiceAccountTokenProvider,
    LoggingEmailDispatcher,
    LoggingPushDispatcher,
    PushDispatcher,
    SesEmailDispatcher,
)
from app.modules.notifications.models import WorkerHeartbeatModel
from app.modules.notifications.repository import SqlAlchemyOutboxRepository
from app.modules.notifications.schemas import WorkerLifecycleState
from app.modules.notifications.service import OutboxProcessorService
from app.modules.payments.reconciliation_service import StripeReconciliationService
from app.modules.payments.service import PaymentLifecycleService

logger = logging.getLogger(__name__)

_PROCESS_WORKER_LOCK = threading.Lock()
_PROCESS_ACTIVE_WORKER_ID: str | None = None
_T = TypeVar("_T")


class _WorkerStopRequestedError(Exception):
    """Internal control-flow signal when stop was requested before starting work."""


class _ShutdownDeadlineExceededError(Exception):
    """Internal signal raised when in-flight work exceeds worker_shutdown_grace_seconds."""


@dataclass(frozen=True, slots=True)
class WorkerHealthEvaluation:
    """Evaluated operational snapshot and staleness assessment for one worker."""

    worker_id: str
    worker_type: str
    status: str
    last_heartbeat_at: datetime
    heartbeat_age_seconds: float
    last_started_at: datetime
    last_success_at: datetime | None
    last_progress_at: datetime | None
    last_operation: str | None
    current_operation: str | None
    last_error: str | None
    consecutive_failures: int
    processed_count: int
    retry_count: int
    failed_count: int
    last_duration_ms: float | None
    is_stale: bool
    stale_reasons: tuple[str, ...]


def evaluate_worker_health(
    row: WorkerHeartbeatModel,
    *,
    now: datetime,
    stale_threshold_seconds: int,
    repeated_failure_threshold: int,
    has_due_pending_jobs: bool,
) -> WorkerHealthEvaluation:
    """Classify worker freshness, progress stagnation, and repeated failures without killing."""
    heartbeat_age_seconds = round(max(0.0, (now - row.last_heartbeat_at).total_seconds()), 2)
    stale_reasons: list[str] = []

    if (
        row.status != WorkerLifecycleState.STOPPED.value
        and heartbeat_age_seconds > stale_threshold_seconds
    ):
        stale_reasons.append("HEARTBEAT_EXPIRED")

    if has_due_pending_jobs and row.status == WorkerLifecycleState.RUNNING.value:
        progress_anchor = row.last_progress_at or row.last_started_at
        if (now - progress_anchor).total_seconds() > stale_threshold_seconds:
            stale_reasons.append("PROGRESS_STALLED")

    if row.consecutive_failures >= repeated_failure_threshold:
        stale_reasons.append("REPEATED_FAILURES")

    return WorkerHealthEvaluation(
        worker_id=row.worker_id,
        worker_type=row.worker_type,
        status=row.status,
        last_heartbeat_at=row.last_heartbeat_at,
        heartbeat_age_seconds=heartbeat_age_seconds,
        last_started_at=row.last_started_at,
        last_success_at=row.last_success_at,
        last_progress_at=row.last_progress_at,
        last_operation=row.last_operation,
        current_operation=row.current_operation,
        last_error=row.last_error,
        consecutive_failures=row.consecutive_failures,
        processed_count=row.processed_count,
        retry_count=row.retry_count,
        failed_count=row.failed_count,
        last_duration_ms=row.last_duration_ms,
        is_stale=bool(stale_reasons),
        stale_reasons=tuple(stale_reasons),
    )


def build_worker_id() -> str:
    """Build a unique worker identifier combining hostname, PID, and task slot."""
    return f"{socket.gethostname()}:{os.getpid()}"[:100]


def build_email_dispatcher(settings: Settings) -> EmailDispatcher:
    """Build AWS SES v2 dispatcher when enabled, or structured logging fallback."""
    if settings.ses_enabled:
        if (
            not settings.ses_from_email
            or not settings.ses_access_key_id
            or not settings.ses_secret_access_key
        ):
            raise ValueError(
                "SES_ENABLED=true requires SES_FROM_EMAIL, SES_ACCESS_KEY_ID, "
                "and SES_SECRET_ACCESS_KEY."
            )
        return SesEmailDispatcher(
            region=settings.ses_region,
            from_email=settings.ses_from_email,
            access_key_id=settings.ses_access_key_id,
            secret_access_key=settings.ses_secret_access_key,
            endpoint_url=settings.ses_endpoint_url,
        )
    return LoggingEmailDispatcher()


def build_push_dispatcher(settings: Settings) -> PushDispatcher:
    """Build FCM HTTP v1 dispatcher when enabled, or structured logging fallback."""
    if settings.fcm_enabled:
        if not settings.fcm_project_id:
            raise ValueError("FCM_ENABLED=true requires FCM_PROJECT_ID.")
        if settings.fcm_service_account_json.strip():
            token_provider = GoogleServiceAccountTokenProvider(settings.fcm_service_account_json)
            return FcmPushDispatcher(
                project_id=settings.fcm_project_id,
                access_token_provider=token_provider.get_token,
            )
        if not settings.fcm_access_token:
            raise ValueError(
                "FCM_ENABLED=true requires FCM_SERVICE_ACCOUNT_JSON or FCM_ACCESS_TOKEN."
            )
        if settings.app_env == "production":
            raise ValueError(
                "Production FCM_ENABLED=true requires FCM_SERVICE_ACCOUNT_JSON for token refresh."
            )
        token = settings.fcm_access_token
        return FcmPushDispatcher(
            project_id=settings.fcm_project_id,
            access_token_provider=lambda: token,
        )
    return LoggingPushDispatcher()


class OutboxWorker:
    """Async worker loop executing outbox polling, lease reaping, recovery, and maintenance."""

    def __init__(
        self,
        *,
        processor: OutboxProcessorService,
        settings: Settings,
        worker_id: str | None = None,
        worker_type: str = "outbox_worker",
        rate_limit_cleanup_fn: Callable[[], Awaitable[int]] | None = None,
        enrichment_cleanup_fn: Callable[[], Awaitable[int]] | None = None,
        heartbeat_path: str | Path | None = None,
        heartbeat_writer_fn: Callable[..., Awaitable[None]] | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        utc_now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._processor = processor
        self._settings = settings
        self.worker_id = worker_id or build_worker_id()
        self.worker_type = worker_type
        self._rate_limit_cleanup_fn = rate_limit_cleanup_fn
        self._enrichment_cleanup_fn = enrichment_cleanup_fn
        raw_heartbeat = (
            heartbeat_path if heartbeat_path is not None else settings.worker_heartbeat_path
        )
        self._heartbeat_path = Path(raw_heartbeat) if str(raw_heartbeat).strip() else None
        if heartbeat_writer_fn is not None:
            self._heartbeat_writer_fn: Callable[..., Awaitable[None]] | None = heartbeat_writer_fn
        elif session_factory is not None:
            self._heartbeat_writer_fn = self._make_default_db_heartbeat_writer(session_factory)
        else:
            self._heartbeat_writer_fn = None
        self._utc_now_fn = utc_now_fn
        self._stop_event = asyncio.Event()
        self._heartbeat_stop_event = asyncio.Event()
        self._heartbeat_write_lock = asyncio.Lock()
        self._stop_requested_mono: float | None = None
        self._terminal_state_locked = False
        self.shutdown_timed_out = False
        self.state = WorkerLifecycleState.STOPPED
        self._last_started_at: datetime | None = None
        self._last_success_at: datetime | None = None
        self._last_progress_at: datetime | None = None
        self._last_operation: str | None = None
        self._current_operation: str | None = None
        self._last_error: str | None = None
        self._consecutive_failures = 0
        self._last_duration_ms: float | None = None
        self._last_db_heartbeat_mono: float | None = None
        self._last_persisted_status: str | None = None
        self._last_persisted_failures = 0

    @staticmethod
    def _make_default_db_heartbeat_writer(
        session_factory: async_sessionmaker[AsyncSession],
    ) -> Callable[..., Awaitable[None]]:
        async def _write(**kwargs: Any) -> None:
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                repo = SqlAlchemyOutboxRepository(uow.session)
                await repo.upsert_worker_heartbeat(**kwargs)
                await uow.commit()

        return _write

    def request_stop(self) -> None:
        """Signal the worker loop to drain in-flight work and enforce the shutdown deadline."""
        if not self._stop_event.is_set():
            self._stop_requested_mono = time.monotonic()
        if self.state in {WorkerLifecycleState.STARTING, WorkerLifecycleState.RUNNING}:
            self.state = WorkerLifecycleState.DRAINING
        self._stop_event.set()

    def _remaining_shutdown_grace_seconds(self) -> float:
        if self._stop_requested_mono is None:
            return float(self._settings.worker_shutdown_grace_seconds)
        elapsed = time.monotonic() - self._stop_requested_mono
        return max(0.0, float(self._settings.worker_shutdown_grace_seconds) - elapsed)

    async def _await_with_shutdown_deadline(self, awaitable: Awaitable[_T]) -> _T:
        """Run in-flight work normally; once stopping starts, bound completion to shutdown grace."""
        if self._stop_event.is_set():
            if inspect.iscoroutine(awaitable):
                awaitable.close()
            raise _WorkerStopRequestedError()

        async def _drive() -> _T:
            return await awaitable

        work_task: asyncio.Task[_T] = asyncio.create_task(_drive())
        stop_task: asyncio.Task[bool] = asyncio.create_task(self._stop_event.wait())
        try:
            done, _pending = await asyncio.wait(
                {work_task, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if work_task in done:
                return await work_task

            remaining = self._remaining_shutdown_grace_seconds()
            try:
                return await asyncio.wait_for(work_task, timeout=remaining)
            except TimeoutError as exc:
                self.shutdown_timed_out = True
                work_task.cancel()
                with contextlib.suppress(BaseException):
                    await work_task
                raise _ShutdownDeadlineExceededError(
                    "Worker shutdown grace deadline expired before in-flight work completed."
                ) from exc
        except BaseException:
            if not work_task.done():
                work_task.cancel()
                with contextlib.suppress(BaseException):
                    await work_task
            raise
        finally:
            if not stop_task.done():
                stop_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stop_task

    def _write_heartbeat(self) -> None:
        if self._heartbeat_path is None:
            return
        try:
            self._heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
            self._heartbeat_path.write_text(
                f"{self._utc_now_fn().isoformat()} worker_id={self.worker_id} "
                f"state={self.state.value}\n",
                encoding="utf-8",
            )
        except OSError:
            logger.warning(
                "outbox.worker.heartbeat_write_failed",
                extra={"worker_id": self.worker_id, "path": str(self._heartbeat_path)},
            )

    async def _persist_db_heartbeat(
        self,
        *,
        force: bool = False,
        processed_delta: int = 0,
        retry_delta: int = 0,
        failed_delta: int = 0,
        clear_last_error: bool = False,
        from_background: bool = False,
    ) -> None:
        if self._heartbeat_writer_fn is None:
            return
        if from_background and (
            self._heartbeat_write_lock.locked()
            or self._terminal_state_locked
            or self._heartbeat_stop_event.is_set()
        ):
            return

        async with self._heartbeat_write_lock:
            if from_background and (
                self._terminal_state_locked or self._heartbeat_stop_event.is_set()
            ):
                return

            now = self._utc_now_fn()
            now_mono = time.monotonic()
            snapshot_status = self.state.value
            snapshot_failures = self._consecutive_failures
            status_changed = self._last_persisted_status != snapshot_status
            failures_changed = self._last_persisted_failures != snapshot_failures
            has_work_delta = processed_delta > 0 or retry_delta > 0 or failed_delta > 0
            interval_elapsed = (
                self._last_db_heartbeat_mono is None
                or (now_mono - self._last_db_heartbeat_mono)
                >= self._settings.worker_heartbeat_interval_seconds
            )
            if not (
                force or status_changed or failures_changed or has_work_delta or interval_elapsed
            ):
                return

            started_at = self._last_started_at or now
            try:
                await asyncio.wait_for(
                    self._heartbeat_writer_fn(
                        worker_id=self.worker_id,
                        worker_type=self.worker_type,
                        status=snapshot_status,
                        current_operation=self._current_operation,
                        last_heartbeat_at=now,
                        last_started_at=started_at,
                        last_success_at=self._last_success_at,
                        last_progress_at=self._last_progress_at,
                        last_operation=self._last_operation,
                        last_error=self._last_error,
                        clear_last_error=clear_last_error,
                        consecutive_failures=snapshot_failures,
                        processed_delta=processed_delta,
                        retry_delta=retry_delta,
                        failed_delta=failed_delta,
                        last_duration_ms=self._last_duration_ms,
                    ),
                    timeout=3.0,
                )
                self._last_db_heartbeat_mono = time.monotonic()
                self._last_persisted_status = snapshot_status
                self._last_persisted_failures = snapshot_failures
            except Exception as exc:
                logger.warning(
                    "outbox.worker.db_heartbeat_failed",
                    extra={"worker_id": self.worker_id, "error_type": type(exc).__name__},
                )

    async def _heartbeat_loop(self) -> None:
        """Persist independent periodic liveness heartbeats while work executes."""
        interval = max(0.01, float(self._settings.worker_heartbeat_interval_seconds))
        while not self._heartbeat_stop_event.is_set() and not self._terminal_state_locked:
            try:
                await asyncio.wait_for(self._heartbeat_stop_event.wait(), timeout=interval)
                break
            except TimeoutError:
                pass
            if self._heartbeat_stop_event.is_set() or self._terminal_state_locked:
                break
            await self._persist_db_heartbeat(force=False, from_background=True)

    async def run_once(self, *, run_maintenance: bool = True) -> None:
        """Execute one reap/schedule pass (optional) and one outbox batch tick."""
        self._heartbeat_stop_event.clear()
        self._terminal_state_locked = False
        self.shutdown_timed_out = False
        started_at = self._utc_now_fn()
        self._last_started_at = started_at
        self.state = WorkerLifecycleState.STARTING
        self._current_operation = "worker.run_once"
        await self._persist_db_heartbeat(force=True)
        self.state = WorkerLifecycleState.RUNNING
        heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        batch_started = time.monotonic()
        processed_delta = 0
        retry_delta = 0
        failed_delta = 0
        try:
            if run_maintenance:
                await self._processor.reap_stuck_leases()
                await self._processor.schedule_periodic_stale_payment_recovery(
                    interval_seconds=self._settings.outbox_stale_recovery_interval_seconds,
                )
                await self._processor.schedule_daily_stripe_reconciliation()
                if self._rate_limit_cleanup_fn is not None:
                    await self._rate_limit_cleanup_fn()
                if self._enrichment_cleanup_fn is not None:
                    await self._enrichment_cleanup_fn()
            self._current_operation = "outbox.process_next_batch"
            result = await self._processor.process_next_batch(
                worker_id=self.worker_id,
                batch_size=self._settings.outbox_batch_size,
                lease_ttl_seconds=self._settings.outbox_lease_ttl_seconds,
                execution_timeout_seconds=self._settings.outbox_execution_timeout_seconds,
                stop_event=self._stop_event,
            )
            if run_maintenance:
                await self._processor.get_health_metrics()
            now_done = self._utc_now_fn()
            self._last_duration_ms = round((time.monotonic() - batch_started) * 1000.0, 2)
            self._last_operation = "outbox.process_next_batch"
            self._last_success_at = now_done
            sent_count = _safe_int(getattr(result, "sent", 0))
            retry_delta = _safe_int(getattr(result, "retried", 0))
            failed_delta = _safe_int(getattr(result, "dead_lettered", 0))
            processed_delta = sent_count + retry_delta + failed_delta
            if processed_delta > 0:
                self._last_progress_at = now_done
            self._consecutive_failures = 0
            self._last_error = None
        except Exception as exc:
            self._terminal_state_locked = True
            self._heartbeat_stop_event.set()
            if not heartbeat_task.done():
                heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat_task
            self.state = WorkerLifecycleState.ERROR
            self._consecutive_failures += 1
            self._last_error = redact_sensitive_text(str(exc))[:500]
            await self._persist_db_heartbeat(force=True, failed_delta=1)
            raise
        finally:
            self._heartbeat_stop_event.set()
            if not heartbeat_task.done():
                heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat_task
            self._current_operation = None

        self._terminal_state_locked = True
        self.state = WorkerLifecycleState.STOPPED
        self._write_heartbeat()
        await self._persist_db_heartbeat(
            force=True,
            processed_delta=processed_delta,
            retry_delta=retry_delta,
            failed_delta=failed_delta,
            clear_last_error=True,
        )

    async def run_forever(self) -> None:
        """Run polling, lease reaping, and periodic recovery loops resiliently until stopped."""
        global _PROCESS_ACTIVE_WORKER_ID
        with _PROCESS_WORKER_LOCK:
            if _PROCESS_ACTIVE_WORKER_ID is not None:
                raise RuntimeError(
                    f"Worker '{_PROCESS_ACTIVE_WORKER_ID}' is already running in this process."
                )
            _PROCESS_ACTIVE_WORKER_ID = self.worker_id

        self._heartbeat_stop_event.clear()
        self._terminal_state_locked = False
        self.shutdown_timed_out = False
        self._last_started_at = self._utc_now_fn()
        self.state = WorkerLifecycleState.STARTING
        self._current_operation = "worker.startup"
        logger.info("outbox.worker.started", extra={"worker_id": self.worker_id})
        await self._persist_db_heartbeat(force=True)
        if not self._stop_event.is_set():
            self.state = WorkerLifecycleState.RUNNING

        heartbeat_task: asyncio.Task[None] = asyncio.create_task(self._heartbeat_loop())
        last_reap = 0.0
        last_stale_schedule = 0.0
        last_reconcile_schedule = 0.0
        last_reconcile_utc_date = None
        last_cleanup = 0.0
        consecutive_errors = 0

        try:
            while not self._stop_event.is_set():
                wait_seconds = self._settings.outbox_poll_interval_seconds
                processed_delta = 0
                retry_delta = 0
                failed_delta = 0
                clear_error = False
                tick_started = time.monotonic()
                try:
                    now_mono = time.monotonic()
                    now_utc_date = self._utc_now_fn().astimezone(UTC).date()
                    if (
                        last_reap == 0.0
                        or now_mono - last_reap >= self._settings.outbox_reap_interval_seconds
                    ):
                        self._current_operation = "outbox.reap_stuck_leases"
                        await self._await_with_shutdown_deadline(
                            self._processor.reap_stuck_leases()
                        )
                        await self._await_with_shutdown_deadline(
                            self._processor.get_health_metrics()
                        )
                        last_reap = now_mono

                    if not self._stop_event.is_set() and (
                        last_stale_schedule == 0.0
                        or now_mono - last_stale_schedule
                        >= self._settings.outbox_stale_recovery_interval_seconds
                    ):
                        self._current_operation = "outbox.schedule_stale_recovery"
                        await self._await_with_shutdown_deadline(
                            self._processor.schedule_periodic_stale_payment_recovery(
                                interval_seconds=(
                                    self._settings.outbox_stale_recovery_interval_seconds
                                ),
                            )
                        )
                        last_stale_schedule = now_mono

                    should_reconcile = False
                    if last_reconcile_utc_date is None:
                        should_reconcile = True
                    elif self._settings.outbox_reconcile_interval_seconds >= 86400:
                        should_reconcile = now_utc_date != last_reconcile_utc_date
                    elif (
                        now_mono - last_reconcile_schedule
                        >= self._settings.outbox_reconcile_interval_seconds
                    ):
                        should_reconcile = True

                    if should_reconcile and not self._stop_event.is_set():
                        self._current_operation = "outbox.schedule_reconciliation"
                        await self._await_with_shutdown_deadline(
                            self._processor.schedule_daily_stripe_reconciliation()
                        )
                        last_reconcile_schedule = now_mono
                        last_reconcile_utc_date = now_utc_date

                    if (
                        not self._stop_event.is_set()
                        and (
                            self._rate_limit_cleanup_fn is not None
                            or self._enrichment_cleanup_fn is not None
                        )
                        and (
                            last_cleanup == 0.0
                            or now_mono - last_cleanup
                            >= self._settings.outbox_maintenance_interval_seconds
                        )
                    ):
                        if self._rate_limit_cleanup_fn is not None:
                            self._current_operation = "auth.rate_limit_cleanup"
                            deleted_events = await self._await_with_shutdown_deadline(
                                self._rate_limit_cleanup_fn()
                            )
                            logger.info(
                                "auth.rate_limit.maintenance_completed",
                                extra={
                                    "worker_id": self.worker_id,
                                    "deleted_count": deleted_events,
                                },
                            )
                        if self._enrichment_cleanup_fn is not None:
                            self._current_operation = "catalogue.enrichment_maintenance"
                            cleaned_enrichment = await self._await_with_shutdown_deadline(
                                self._enrichment_cleanup_fn()
                            )
                            logger.info(
                                "catalogue.enrichment.maintenance_completed",
                                extra={
                                    "worker_id": self.worker_id,
                                    "cleaned_count": cleaned_enrichment,
                                },
                            )
                        last_cleanup = now_mono

                    if self._stop_event.is_set():
                        break

                    self._current_operation = "outbox.process_next_batch"
                    result = await self._await_with_shutdown_deadline(
                        self._processor.process_next_batch(
                            worker_id=self.worker_id,
                            batch_size=self._settings.outbox_batch_size,
                            lease_ttl_seconds=self._settings.outbox_lease_ttl_seconds,
                            execution_timeout_seconds=(
                                self._settings.outbox_execution_timeout_seconds
                            ),
                            stop_event=self._stop_event,
                        )
                    )
                    now_done = self._utc_now_fn()
                    self._last_duration_ms = round((time.monotonic() - tick_started) * 1000.0, 2)
                    self._last_operation = "outbox.process_next_batch"
                    self._last_success_at = now_done
                    sent_count = _safe_int(getattr(result, "sent", 0))
                    retry_delta = _safe_int(getattr(result, "retried", 0))
                    failed_delta = _safe_int(getattr(result, "dead_lettered", 0))
                    claimed_count = _safe_int(getattr(result, "claimed", 0))
                    processed_delta = sent_count + retry_delta + failed_delta
                    if processed_delta > 0:
                        self._last_progress_at = now_done
                    consecutive_errors = 0
                    self._consecutive_failures = 0
                    clear_error = self._last_error is not None
                    self._last_error = None
                    if self.state == WorkerLifecycleState.ERROR:
                        self.state = (
                            WorkerLifecycleState.DRAINING
                            if self._stop_event.is_set()
                            else WorkerLifecycleState.RUNNING
                        )
                    self._write_heartbeat()
                    await self._persist_db_heartbeat(
                        processed_delta=processed_delta,
                        retry_delta=retry_delta,
                        failed_delta=failed_delta,
                        clear_last_error=clear_error,
                    )
                    if (
                        not self._stop_event.is_set()
                        and claimed_count >= self._settings.outbox_batch_size
                    ):
                        continue

                except _WorkerStopRequestedError:
                    break
                except _ShutdownDeadlineExceededError as exc:
                    self.shutdown_timed_out = True
                    self.state = WorkerLifecycleState.ERROR
                    self._consecutive_failures += 1
                    self._last_error = str(exc)
                    logger.error(
                        "outbox.worker.shutdown_deadline_exceeded",
                        extra={
                            "worker_id": self.worker_id,
                            "grace_seconds": self._settings.worker_shutdown_grace_seconds,
                            "operation": self._current_operation,
                            "outcome": "error",
                            "error_code": "WORKER_SHUTDOWN_DEADLINE_EXCEEDED",
                            "error_type": "TimeoutError",
                        },
                    )
                    break
                except Exception as exc:
                    consecutive_errors += 1
                    self._consecutive_failures = consecutive_errors
                    self._last_error = redact_sensitive_text(str(exc))[:500]
                    self.state = (
                        WorkerLifecycleState.DRAINING
                        if self._stop_event.is_set()
                        else WorkerLifecycleState.ERROR
                    )
                    wait_seconds = min(
                        60.0,
                        max(1.0, self._settings.outbox_poll_interval_seconds)
                        * (2 ** min(consecutive_errors - 1, 5)),
                    )
                    logger.exception(
                        "outbox.worker.loop_error",
                        extra={
                            "worker_id": self.worker_id,
                            "consecutive_errors": consecutive_errors,
                            "retry_backoff_seconds": wait_seconds,
                            "error_type": type(exc).__name__,
                        },
                    )
                    await self._persist_db_heartbeat(force=True, failed_delta=1)
                finally:
                    self._current_operation = None

                if self._stop_event.is_set():
                    break
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stop_event.wait(), timeout=wait_seconds)
        finally:
            self._terminal_state_locked = True
            self._heartbeat_stop_event.set()
            if not heartbeat_task.done():
                heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat_task
            self._current_operation = None
            if self.shutdown_timed_out:
                self.state = WorkerLifecycleState.ERROR
            else:
                self.state = WorkerLifecycleState.STOPPED
            self._write_heartbeat()
            await self._persist_db_heartbeat(force=True)
            with _PROCESS_WORKER_LOCK:
                if self.worker_id == _PROCESS_ACTIVE_WORKER_ID:
                    _PROCESS_ACTIVE_WORKER_ID = None
            if self.shutdown_timed_out:
                logger.error(
                    "outbox.worker.stopped_incomplete",
                    extra={"worker_id": self.worker_id, "outcome": "error"},
                )
            else:
                logger.info("outbox.worker.stopped", extra={"worker_id": self.worker_id})


def _safe_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


async def _close_dispatcher_resources(*dispatchers: object) -> None:
    for dispatcher in dispatchers:
        close_fn = getattr(dispatcher, "aclose", None)
        if callable(close_fn):
            with contextlib.suppress(Exception):
                res = close_fn()
                if isinstance(res, Awaitable):
                    await res


async def run_worker_main(*, once: bool = False, settings: Settings | None = None) -> None:
    """Bootstrap database engine, processor, and run worker loop."""
    resolved = settings or get_settings()
    resolved.validate_production_integrations()
    storage_provider = build_media_storage_provider(resolved)
    validate_storage_capabilities(settings=resolved, storage=storage_provider)
    configure_logging(
        resolved.log_level,
        service_name=f"{resolved.app_name}-worker",
        environment=resolved.app_env,
    )
    engine = create_db_engine(resolved)
    session_factory = create_session_factory(engine)
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    payment_lifecycle = PaymentLifecycleService(
        uow_factory=uow_factory,
        gateway=build_payment_gateway(resolved, uow_factory=uow_factory),
        webhook_secret=resolved.stripe_webhook_secret,
        webhook_tolerance_seconds=resolved.stripe_webhook_tolerance_seconds,
    )
    reconciliation_service = StripeReconciliationService(
        uow_factory=uow_factory,
        gateway=build_reconciliation_gateway(resolved),
        alert_email=resolved.reconciliation_alert_email,
    )
    email_dispatcher = build_email_dispatcher(resolved)
    push_dispatcher = build_push_dispatcher(resolved)
    processor = OutboxProcessorService(
        uow_factory=uow_factory,
        email_dispatcher=email_dispatcher,
        push_dispatcher=push_dispatcher,
        outbox_encryption_key=resolved.outbox_encryption_key,
        stale_payment_recovery_fn=payment_lifecycle.recover_stale_payments,
        stripe_reconciliation_fn=reconciliation_service.reconcile_from_outbox_payload,
    )
    worker = OutboxWorker(
        processor=processor,
        settings=resolved,
        session_factory=session_factory,
        rate_limit_cleanup_fn=lambda: purge_stale_rate_limit_events(
            session_factory=session_factory,
            settings=resolved,
        ),
        enrichment_cleanup_fn=lambda: run_catalogue_enrichment_maintenance(
            session_factory=session_factory,
            settings=resolved,
        ),
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, worker.request_stop)

    try:
        if once:
            await worker.run_once(run_maintenance=True)
        else:
            await worker.run_forever()
    finally:
        await _close_dispatcher_resources(email_dispatcher, push_dispatcher)
        await engine.dispose()
    if worker.shutdown_timed_out:
        raise SystemExit(1)


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint (`python -m app.worker`)."""
    parser = argparse.ArgumentParser(description="Grocery Commerce Outbox & Recovery Worker")
    parser.add_argument("--once", action="store_true", help="Run a single poll+reap pass and exit")
    args = parser.parse_args(argv)
    asyncio.run(run_worker_main(once=args.once))


if __name__ == "__main__":
    main()
