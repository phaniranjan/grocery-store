import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from app.config import Settings
from app.modules.notifications.models import WorkerHeartbeatModel
from app.modules.notifications.schemas import (
    OutboxReapResult,
    OutboxTickResult,
    WorkerLifecycleState,
)
from app.worker import OutboxWorker, evaluate_worker_health
from pydantic import ValidationError

pytestmark = pytest.mark.unit


class _FakeHeartbeatRepo:
    def __init__(self) -> None:
        self.writes: list[dict[str, Any]] = []
        self.rows: dict[str, WorkerHeartbeatModel] = {}

    async def upsert_worker_heartbeat(self, **kwargs: Any) -> None:
        self.writes.append(dict(kwargs))
        wid = str(kwargs["worker_id"])
        existing = self.rows.get(wid)
        if existing is None:
            existing = WorkerHeartbeatModel(
                worker_id=wid,
                worker_type=str(kwargs["worker_type"]),
                status=str(kwargs["status"]),
                current_operation=kwargs.get("current_operation"),
                last_heartbeat_at=kwargs["last_heartbeat_at"],
                last_started_at=kwargs["last_started_at"],
                last_success_at=kwargs.get("last_success_at"),
                last_progress_at=kwargs.get("last_progress_at"),
                last_operation=kwargs.get("last_operation"),
                last_error=kwargs.get("last_error"),
                consecutive_failures=int(kwargs.get("consecutive_failures", 0)),
                processed_count=int(kwargs.get("processed_delta", 0)),
                retry_count=int(kwargs.get("retry_delta", 0)),
                failed_count=int(kwargs.get("failed_delta", 0)),
                last_duration_ms=kwargs.get("last_duration_ms"),
                updated_at=kwargs["last_heartbeat_at"],
            )
            self.rows[wid] = existing
        else:
            existing.status = str(kwargs["status"])
            existing.current_operation = kwargs.get("current_operation")
            existing.last_heartbeat_at = kwargs["last_heartbeat_at"]
            if kwargs.get("last_success_at") is not None:
                existing.last_success_at = kwargs["last_success_at"]
            if kwargs.get("last_progress_at") is not None:
                existing.last_progress_at = kwargs["last_progress_at"]
            if kwargs.get("last_operation") is not None:
                existing.last_operation = kwargs["last_operation"]
            if kwargs.get("clear_last_error"):
                existing.last_error = None
            elif kwargs.get("last_error") is not None:
                existing.last_error = kwargs["last_error"]
            existing.consecutive_failures = int(kwargs.get("consecutive_failures", 0))
            existing.processed_count += int(kwargs.get("processed_delta", 0))
            existing.retry_count += int(kwargs.get("retry_delta", 0))
            existing.failed_count += int(kwargs.get("failed_delta", 0))
            existing.updated_at = kwargs["last_heartbeat_at"]


def _make_processor(sent: int = 0) -> AsyncMock:
    proc = AsyncMock()
    proc.reap_stuck_leases = AsyncMock(return_value=OutboxReapResult())
    proc.schedule_periodic_stale_payment_recovery = AsyncMock(return_value=False)
    proc.schedule_daily_stripe_reconciliation = AsyncMock(return_value=False)
    proc.get_health_metrics = AsyncMock(
        return_value=SimpleNamespace(
            pending=0, processing=0, sent=0, dead_letter=0, stuck_processing=0
        )
    )
    proc.process_next_batch = AsyncMock(
        return_value=OutboxTickResult(claimed=sent, sent=sent, retried=0, dead_lettered=0)
    )
    return proc


def test_worker_reliability_settings_validation() -> None:
    with pytest.raises(ValidationError):
        Settings(worker_heartbeat_interval_seconds=0)
    with pytest.raises(ValidationError):
        Settings(worker_stale_threshold_seconds=2)
    with pytest.raises(ValidationError):
        Settings(worker_shutdown_grace_seconds=0.0)
    with pytest.raises(ValidationError):
        Settings(worker_repeated_failure_threshold=0)


@pytest.mark.asyncio
async def test_worker_lifecycle_duplicate_guard_and_throttled_db_heartbeats() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    repo = _FakeHeartbeatRepo()
    proc = _make_processor(sent=0)

    settings = Settings(
        outbox_poll_interval_seconds=0.01,
        worker_heartbeat_interval_seconds=30,
        worker_stale_threshold_seconds=90,
        worker_shutdown_grace_seconds=5.0,
    )
    worker = OutboxWorker(
        processor=proc,
        settings=settings,
        worker_id="worker-node-1:100",
        heartbeat_writer_fn=lambda **kw: repo.upsert_worker_heartbeat(**kw),
        utc_now_fn=lambda: now,
    )
    assert worker.state == WorkerLifecycleState.STOPPED

    poll_count = 0

    async def fake_batch(**_kwargs: object) -> OutboxTickResult:
        nonlocal poll_count
        poll_count += 1
        if poll_count == 1:
            dup_worker = OutboxWorker(processor=proc, settings=settings, worker_id="dup:1")
            with pytest.raises(RuntimeError, match="already running"):
                await dup_worker.run_forever()
        if poll_count >= 3:
            worker.request_stop()
        return OutboxTickResult()

    proc.process_next_batch = AsyncMock(side_effect=fake_batch)

    await worker.run_forever()

    assert worker.state == WorkerLifecycleState.STOPPED
    # STARTING -> RUNNING -> STOPPED only; idle polls skip redundant DB heartbeat writes
    statuses = [w["status"] for w in repo.writes]
    assert WorkerLifecycleState.RUNNING.value in statuses
    assert statuses[-1] == WorkerLifecycleState.STOPPED.value
    assert len(repo.writes) <= 4


def test_evaluate_worker_health_detects_expired_stalled_and_repeated_failures() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    healthy = WorkerHeartbeatModel(
        worker_id="w-healthy",
        worker_type="outbox_worker",
        status="RUNNING",
        last_heartbeat_at=now - timedelta(seconds=10),
        last_started_at=now - timedelta(hours=1),
        last_success_at=now - timedelta(seconds=10),
        last_progress_at=now - timedelta(seconds=10),
        consecutive_failures=0,
        processed_count=20,
        retry_count=0,
        failed_count=0,
        updated_at=now - timedelta(seconds=10),
    )
    h_status = evaluate_worker_health(
        healthy,
        now=now,
        stale_threshold_seconds=90,
        repeated_failure_threshold=5,
        has_due_pending_jobs=True,
    )
    assert h_status.is_stale is False
    assert h_status.stale_reasons == ()

    expired = WorkerHeartbeatModel(
        worker_id="w-expired",
        worker_type="outbox_worker",
        status="RUNNING",
        last_heartbeat_at=now - timedelta(seconds=150),
        last_started_at=now - timedelta(hours=1),
        last_success_at=now - timedelta(seconds=150),
        last_progress_at=now - timedelta(seconds=150),
        consecutive_failures=0,
        processed_count=10,
        retry_count=0,
        failed_count=0,
        updated_at=now - timedelta(seconds=150),
    )
    e_status = evaluate_worker_health(
        expired,
        now=now,
        stale_threshold_seconds=90,
        repeated_failure_threshold=5,
        has_due_pending_jobs=False,
    )
    assert e_status.is_stale is True
    assert "HEARTBEAT_EXPIRED" in e_status.stale_reasons

    stalled = WorkerHeartbeatModel(
        worker_id="w-stalled",
        worker_type="outbox_worker",
        status="RUNNING",
        last_heartbeat_at=now - timedelta(seconds=5),
        last_started_at=now - timedelta(minutes=10),
        last_success_at=now - timedelta(seconds=5),
        last_progress_at=now - timedelta(seconds=120),
        consecutive_failures=0,
        processed_count=10,
        retry_count=0,
        failed_count=0,
        updated_at=now - timedelta(seconds=5),
    )
    s_status = evaluate_worker_health(
        stalled,
        now=now,
        stale_threshold_seconds=90,
        repeated_failure_threshold=5,
        has_due_pending_jobs=True,
    )
    assert s_status.is_stale is True
    assert "PROGRESS_STALLED" in s_status.stale_reasons

    failing = WorkerHeartbeatModel(
        worker_id="w-failing",
        worker_type="outbox_worker",
        status="ERROR",
        last_heartbeat_at=now - timedelta(seconds=5),
        last_started_at=now - timedelta(minutes=10),
        last_success_at=now - timedelta(minutes=10),
        last_progress_at=now - timedelta(minutes=10),
        consecutive_failures=5,
        processed_count=0,
        retry_count=5,
        failed_count=5,
        last_error="External timeout",
        updated_at=now - timedelta(seconds=5),
    )
    f_status = evaluate_worker_health(
        failing,
        now=now,
        stale_threshold_seconds=90,
        repeated_failure_threshold=5,
        has_due_pending_jobs=False,
    )
    assert f_status.is_stale is True
    assert "REPEATED_FAILURES" in f_status.stale_reasons


@pytest.mark.asyncio
async def test_worker_independent_heartbeat_runs_during_long_batch_without_progress() -> None:
    tick_now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)

    def advancing_now() -> datetime:
        nonlocal tick_now
        tick_now = tick_now + timedelta(seconds=3)
        return tick_now

    repo = _FakeHeartbeatRepo()
    proc = _make_processor(sent=1)
    settings = Settings(
        outbox_poll_interval_seconds=0.01,
        worker_heartbeat_interval_seconds=0.05,
        worker_stale_threshold_seconds=5,
        worker_shutdown_grace_seconds=5.0,
    )
    worker = OutboxWorker(
        processor=proc,
        settings=settings,
        worker_id="worker-hb:1",
        heartbeat_writer_fn=lambda **kw: repo.upsert_worker_heartbeat(**kw),
        utc_now_fn=advancing_now,
    )

    during_batch_writes: list[dict[str, Any]] = []
    mid_batch_health: list[tuple[bool, tuple[str, ...]]] = []

    async def slow_batch(**_kwargs: object) -> OutboxTickResult:
        await asyncio.sleep(0.24)
        during_batch_writes.extend(
            [w for w in repo.writes if w["current_operation"] == "outbox.process_next_batch"]
        )
        live_row = repo.rows["worker-hb:1"]
        eval_res = evaluate_worker_health(
            live_row,
            now=live_row.last_heartbeat_at + timedelta(seconds=1),
            stale_threshold_seconds=settings.worker_stale_threshold_seconds,
            repeated_failure_threshold=settings.worker_repeated_failure_threshold,
            has_due_pending_jobs=True,
        )
        mid_batch_health.append((eval_res.is_stale, eval_res.stale_reasons))
        worker.request_stop()
        return OutboxTickResult(claimed=1, sent=1, retried=0, dead_lettered=0)

    proc.process_next_batch = AsyncMock(side_effect=slow_batch)
    await worker.run_forever()

    # Periodic heartbeat task must have fired multiple times while process_next_batch was running
    assert len(during_batch_writes) >= 2
    assert all(w["last_progress_at"] is None for w in during_batch_writes)
    assert mid_batch_health[0][0] is True
    assert "HEARTBEAT_EXPIRED" not in mid_batch_health[0][1]
    assert "PROGRESS_STALLED" in mid_batch_health[0][1]
    # Only after batch processed an item does last_progress_at advance
    progress_writes = [w for w in repo.writes if w["last_progress_at"] is not None]
    assert len(progress_writes) >= 1
    assert repo.rows["worker-hb:1"].status == WorkerLifecycleState.STOPPED.value


@pytest.mark.asyncio
async def test_worker_heartbeat_writes_do_not_overlap_and_do_not_clobber_stopped_state() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    repo = _FakeHeartbeatRepo()
    proc = _make_processor(sent=0)
    active_writers = 0
    max_concurrent_writers = 0

    async def slow_serialized_writer(**kwargs: Any) -> None:
        nonlocal active_writers, max_concurrent_writers
        active_writers += 1
        max_concurrent_writers = max(max_concurrent_writers, active_writers)
        try:
            await asyncio.sleep(0.06)
            await repo.upsert_worker_heartbeat(**kwargs)
        finally:
            active_writers -= 1

    settings = Settings(
        outbox_poll_interval_seconds=0.01,
        worker_heartbeat_interval_seconds=0.02,
        worker_stale_threshold_seconds=90,
        worker_shutdown_grace_seconds=5.0,
    )
    worker = OutboxWorker(
        processor=proc,
        settings=settings,
        worker_id="worker-overlap:1",
        heartbeat_writer_fn=slow_serialized_writer,
        utc_now_fn=lambda: now,
    )

    async def batch_fn(**_kwargs: object) -> OutboxTickResult:
        await asyncio.sleep(0.20)
        worker.request_stop()
        return OutboxTickResult()

    proc.process_next_batch = AsyncMock(side_effect=batch_fn)
    await worker.run_forever()

    assert max_concurrent_writers == 1
    assert repo.writes[-1]["status"] == WorkerLifecycleState.STOPPED.value
    assert repo.rows["worker-overlap:1"].status == WorkerLifecycleState.STOPPED.value


@pytest.mark.asyncio
async def test_worker_heartbeat_handles_writer_timeout_or_error_without_blocking() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    proc = _make_processor(sent=0)
    calls = 0

    async def flaky_writer(**_kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise TimeoutError("simulated DB timeout")
        if calls == 3:
            raise OSError("simulated DB unavailable")

    settings = Settings(
        outbox_poll_interval_seconds=0.01,
        worker_heartbeat_interval_seconds=0.03,
        worker_stale_threshold_seconds=90,
        worker_shutdown_grace_seconds=5.0,
    )
    worker = OutboxWorker(
        processor=proc,
        settings=settings,
        worker_id="worker-flaky-hb:1",
        heartbeat_writer_fn=flaky_writer,
        utc_now_fn=lambda: now,
    )

    async def batch_fn(**_kwargs: object) -> OutboxTickResult:
        await asyncio.sleep(0.12)
        worker.request_stop()
        return OutboxTickResult()

    proc.process_next_batch = AsyncMock(side_effect=batch_fn)
    started = time.monotonic()
    await worker.run_forever()
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert worker.state == WorkerLifecycleState.STOPPED


@pytest.mark.asyncio
async def test_worker_strict_shutdown_deadline_cancels_slow_work_and_persists_error() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    repo = _FakeHeartbeatRepo()
    proc = _make_processor(sent=0)
    settings = Settings(
        outbox_poll_interval_seconds=0.01,
        outbox_execution_timeout_seconds=10.0,
        worker_heartbeat_interval_seconds=0.05,
        worker_stale_threshold_seconds=90,
        worker_shutdown_grace_seconds=0.12,
    )
    worker = OutboxWorker(
        processor=proc,
        settings=settings,
        worker_id="worker-deadline:1",
        heartbeat_writer_fn=lambda **kw: repo.upsert_worker_heartbeat(**kw),
        utc_now_fn=lambda: now,
    )

    batch_started = asyncio.Event()
    batch_cancelled = False

    async def hung_batch(**_kwargs: object) -> OutboxTickResult:
        nonlocal batch_cancelled
        batch_started.set()
        try:
            await asyncio.sleep(5.0)
        except asyncio.CancelledError:
            batch_cancelled = True
            raise
        return OutboxTickResult()

    proc.process_next_batch = AsyncMock(side_effect=hung_batch)

    runner = asyncio.create_task(worker.run_forever())
    await batch_started.wait()
    stop_at = time.monotonic()
    worker.request_stop()
    assert worker.state == WorkerLifecycleState.DRAINING
    await runner
    drain_elapsed = time.monotonic() - stop_at

    assert batch_cancelled is True
    assert drain_elapsed < 0.6
    assert worker.shutdown_timed_out is True
    assert worker.state.value == WorkerLifecycleState.ERROR.value
    assert repo.rows["worker-deadline:1"].status == WorkerLifecycleState.ERROR.value
    assert repo.writes[-1]["status"] == WorkerLifecycleState.ERROR.value
    assert "deadline" in (repo.rows["worker-deadline:1"].last_error or "").lower()

    # Duplicate guard lock must be released so a replacement worker can start cleanly
    replacement = OutboxWorker(
        processor=_make_processor(sent=0),
        settings=settings,
        worker_id="worker-replacement:2",
        utc_now_fn=lambda: now,
    )
    replacement.request_stop()
    await replacement.run_forever()
    assert replacement.state == WorkerLifecycleState.STOPPED


@pytest.mark.asyncio
async def test_worker_graceful_shutdown_completes_within_deadline_and_persists_stopped() -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    repo = _FakeHeartbeatRepo()
    proc = _make_processor(sent=1)
    settings = Settings(
        outbox_poll_interval_seconds=0.01,
        outbox_execution_timeout_seconds=10.0,
        worker_heartbeat_interval_seconds=0.05,
        worker_stale_threshold_seconds=90,
        worker_shutdown_grace_seconds=0.5,
    )
    worker = OutboxWorker(
        processor=proc,
        settings=settings,
        worker_id="worker-graceful:1",
        heartbeat_writer_fn=lambda **kw: repo.upsert_worker_heartbeat(**kw),
        utc_now_fn=lambda: now,
    )

    batch_started = asyncio.Event()

    async def quick_batch(**_kwargs: object) -> OutboxTickResult:
        batch_started.set()
        await asyncio.sleep(0.08)
        return OutboxTickResult(claimed=1, sent=1, retried=0, dead_lettered=0)

    proc.process_next_batch = AsyncMock(side_effect=quick_batch)
    runner = asyncio.create_task(worker.run_forever())
    await batch_started.wait()
    worker.request_stop()
    await runner

    assert worker.shutdown_timed_out is False
    assert worker.state == WorkerLifecycleState.STOPPED
    assert repo.rows["worker-graceful:1"].status == WorkerLifecycleState.STOPPED.value
