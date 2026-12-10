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
            existing.last_heartbeat_at = kwargs["last_heartbeat_at"]
            existing.consecutive_failures = int(kwargs.get("consecutive_failures", 0))
            existing.processed_count += int(kwargs.get("processed_delta", 0))
            existing.retry_count += int(kwargs.get("retry_delta", 0))
            existing.failed_count += int(kwargs.get("failed_delta", 0))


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
