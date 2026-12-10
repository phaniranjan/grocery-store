import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.notifications.dispatchers import OutboxDispatchError
from app.modules.notifications.models import OutboxJobModel
from app.modules.notifications.repository import SqlAlchemyOutboxRepository
from app.modules.notifications.schemas import (
    DevicePlatform,
    OutboxJobStatus,
    OutboxJobType,
    RegisterDeviceTokenRequest,
)
from app.modules.notifications.service import (
    DeviceNotificationService,
    OutboxProcessorService,
)
from sqlalchemy import text

from tests.integration.test_orders_postgres import _seed_postgres_world
from tests.integration.test_payments_postgres import _run_alembic


class _PgSpyEmailDispatcher:
    def __init__(self, *, fail_prefix: str | None = None, delay: float = 0.02) -> None:
        self.fail_prefix = fail_prefix
        self.delay = delay
        self.deliveries: list[tuple[str, str, str]] = []
        self._lock = asyncio.Lock()

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        del body_html
        await asyncio.sleep(self.delay)
        if self.fail_prefix and self.fail_prefix in subject:
            raise OutboxDispatchError("Simulated SES outage")
        async with self._lock:
            self.deliveries.append((to_email, subject, body_text))


class _PgSpyPushDispatcher:
    def __init__(self, *, invalid_token: str) -> None:
        self.invalid_token = invalid_token
        self.deliveries: list[tuple[list[str], str]] = []

    async def send_push(
        self,
        *,
        tokens: Sequence[str],
        title: str,
        body: str,
        data: dict[str, str],
    ) -> list[str]:
        del body, data
        self.deliveries.append((list(tokens), title))
        return [t for t in tokens if t == self.invalid_token]


@pytest.fixture
async def outbox_migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for outbox integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_postgres_outbox_skip_locked_lease_reaper_dlq_and_device_tokens(
    outbox_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(outbox_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            other_user_id = uuid4()
            await uow.session.execute(
                text(
                    """
                    INSERT INTO users (
                        id, email, password_hash, role, is_active, created_at, updated_at
                    )
                    VALUES (:id, 'other@example.ie', 'hash', 'CUSTOMER', TRUE, :now, :now)
                    """
                ),
                {"id": other_user_id, "now": now},
            )
            await uow.commit()

        # 1. Device token upsert, ownership reassignment, and IDOR-safe deregistration
        device_svc = DeviceNotificationService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            now_fn=lambda: now,
        )
        valid_token = "fcm-valid-token-pg-111"
        stale_token = "fcm-stale-token-pg-222"
        await device_svc.register_device(
            ids["cust_user_id"],
            RegisterDeviceTokenRequest(platform=DevicePlatform.IOS, fcm_token=valid_token),
        )
        await device_svc.register_device(
            other_user_id,
            RegisterDeviceTokenRequest(platform=DevicePlatform.ANDROID, fcm_token=stale_token),
        )
        # Reassign stale_token onto primary customer user cleanly via ON CONFLICT
        await device_svc.register_device(
            ids["cust_user_id"],
            RegisterDeviceTokenRequest(platform=DevicePlatform.IOS, fcm_token=stale_token),
        )
        # Other user cannot deactivate primary user's reassigned token
        await device_svc.deregister_device(other_user_id, stale_token)

        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            token_count = (
                await uow.session.execute(
                    text("SELECT COUNT(*) FROM device_tokens WHERE is_active = TRUE")
                )
            ).scalar_one()
            assert token_count == 2

        # 2. Enqueue 4 email jobs + 1 push job + 2 stuck leases
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyOutboxRepository(uow.session)
            for idx in range(4):
                await repo.add_job(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type=OutboxJobType.SEND_EMAIL.value,
                        dedupe_key=f"pg-email-{idx}",
                        payload={
                            "event": "ORDER_CONFIRMED",
                            "order_id": str(uuid4()),
                            "order_number": f"ORD-PG-{idx}",
                            "customer_id": str(ids["profile_id"]),
                            "total_amount": "19.99",
                        },
                        status=OutboxJobStatus.PENDING.value,
                        attempts=0,
                        max_attempts=5,
                        next_retry_at=now - timedelta(seconds=10 - idx),
                        created_at=now,
                    )
                )
            await repo.add_job(
                OutboxJobModel(
                    id=uuid4(),
                    job_type=OutboxJobType.SEND_PUSH.value,
                    dedupe_key="pg-push-1",
                    payload={
                        "customer_id": str(ids["profile_id"]),
                        "title": "Packed",
                        "body": "Ready soon",
                        "data": {"order_number": "ORD-PG-0"},
                    },
                    status=OutboxJobStatus.PENDING.value,
                    attempts=0,
                    max_attempts=5,
                    next_retry_at=now,
                    created_at=now,
                )
            )
            await uow.commit()

        # Concurrent FOR UPDATE SKIP LOCKED workers claim distinct jobs with zero duplicates
        email_spy = _PgSpyEmailDispatcher()
        push_spy = _PgSpyPushDispatcher(invalid_token=stale_token)
        proc_a = OutboxProcessorService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            email_dispatcher=email_spy,
            push_dispatcher=push_spy,
            outbox_encryption_key=outbox_migrated_db.outbox_encryption_key,
            now_fn=lambda: now,
        )
        proc_b = OutboxProcessorService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            email_dispatcher=email_spy,
            push_dispatcher=push_spy,
            outbox_encryption_key=outbox_migrated_db.outbox_encryption_key,
            now_fn=lambda: now,
        )

        res_a, res_b = await asyncio.gather(
            proc_a.process_next_batch(worker_id="worker-a", batch_size=3),
            proc_b.process_next_batch(worker_id="worker-b", batch_size=3),
        )
        assert res_a.claimed + res_b.claimed == 5
        assert res_a.sent + res_b.sent == 5
        assert len(email_spy.deliveries) == 4
        assert len({d[1] for d in email_spy.deliveries}) == 4

        # Unregistered token from FCM push response was automatically deactivated in Postgres
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            rows = (
                await uow.session.execute(
                    text("SELECT fcm_token, is_active FROM device_tokens ORDER BY fcm_token")
                )
            ).all()
            assert {str(tok): bool(active) for tok, active in rows} == {
                stale_token: False,
                valid_token: True,
            }

        # 3. Seed expired leases & verify 60s reaper recovers retryable and dead-letters exhausted
        reclaim_id = uuid4()
        exhausted_id = uuid4()
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyOutboxRepository(uow.session)
            await repo.add_job(
                OutboxJobModel(
                    id=reclaim_id,
                    job_type=OutboxJobType.SEND_EMAIL.value,
                    dedupe_key="pg-stuck-reclaim",
                    payload={
                        "event": "ORDER_CONFIRMED",
                        "order_id": str(uuid4()),
                        "order_number": "ORD-RECLAIM",
                        "customer_id": str(ids["profile_id"]),
                        "total_amount": "10.00",
                    },
                    status=OutboxJobStatus.PROCESSING.value,
                    attempts=2,
                    max_attempts=5,
                    locked_by="crashed-pod",
                    locked_at=now - timedelta(minutes=5),
                    lease_expires_at=now - timedelta(seconds=30),
                    next_retry_at=now - timedelta(minutes=5),
                    created_at=now - timedelta(minutes=6),
                )
            )
            await repo.add_job(
                OutboxJobModel(
                    id=exhausted_id,
                    job_type=OutboxJobType.SEND_EMAIL.value,
                    dedupe_key="pg-stuck-dlq",
                    payload={
                        "event": "ORDER_CONFIRMED",
                        "order_id": str(uuid4()),
                        "order_number": "ORD-DLQ",
                        "customer_id": str(ids["profile_id"]),
                        "total_amount": "10.00",
                    },
                    status=OutboxJobStatus.PROCESSING.value,
                    attempts=4,
                    max_attempts=5,
                    locked_by="crashed-pod",
                    locked_at=now - timedelta(minutes=5),
                    lease_expires_at=now - timedelta(seconds=30),
                    next_retry_at=now - timedelta(minutes=5),
                    created_at=now - timedelta(minutes=6),
                )
            )
            await uow.commit()

        pre_metrics = await proc_a.get_health_metrics()
        assert pre_metrics.stuck_processing == 2

        reap = await proc_a.reap_stuck_leases()
        assert reap.reclaimed_to_pending == 1
        assert reap.moved_to_dead_letter == 1

        # Reclaimed job is processed and delivered cleanly on next poll
        after_reap = await proc_a.process_next_batch(worker_id="worker-a", batch_size=5)
        assert after_reap.sent == 1

        # Periodic stale recovery enqueue is idempotent within the same bucket
        assert await proc_a.schedule_periodic_stale_payment_recovery(interval_seconds=60) is True
        assert await proc_b.schedule_periodic_stale_payment_recovery(interval_seconds=60) is False

        post_metrics = await proc_a.get_health_metrics()
        assert post_metrics.stuck_processing == 0
        assert post_metrics.dead_letter == 1
        assert post_metrics.sent == 6
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_repeated_lease_expiry_cycles_exhaust_budget_to_dead_letter(
    outbox_migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine, create_session_factory

    engine = create_db_engine(outbox_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            repo = SqlAlchemyOutboxRepository(uow.session)
            job_id = uuid4()
            await repo.add_job(
                OutboxJobModel(
                    id=job_id,
                    job_type=OutboxJobType.SEND_EMAIL.value,
                    dedupe_key=f"pg-crash-loop-{job_id}",
                    payload={
                        "event": "ORDER_CONFIRMED",
                        "order_id": str(uuid4()),
                        "order_number": "ORD-CRASH-LOOP",
                        "customer_id": str(ids["profile_id"]),
                        "total_amount": "12.50",
                    },
                    status=OutboxJobStatus.PENDING.value,
                    attempts=0,
                    max_attempts=5,
                    next_retry_at=now,
                    created_at=now,
                )
            )
            await uow.commit()

        # Simulate 5 consecutive worker crashes after claim, waiting for each 120s lease to expire
        for attempt in range(1, 6):
            claim_time = now + timedelta(minutes=3 * (attempt - 1))
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                repo = SqlAlchemyOutboxRepository(uow.session)
                claimed = await repo.claim_pending_jobs(
                    worker_id=f"crashed-worker-{attempt}",
                    now=claim_time,
                    batch_size=10,
                    lease_ttl_seconds=120,
                )
                assert [j.id for j in claimed] == [job_id]
                await uow.commit()

            # Worker crashes without calling mark_sent or mark_failed_attempt; reaper runs at +121s
            reap_time = claim_time + timedelta(seconds=121)
            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                repo = SqlAlchemyOutboxRepository(uow.session)
                reap_res = await repo.reap_expired_leases(now=reap_time)
                await uow.commit()

            async with SqlAlchemyUnitOfWork(session_factory) as uow:
                row = (
                    await uow.session.execute(
                        text(
                            "SELECT status, attempts, dead_lettered_at, locked_by "
                            "FROM outbox_jobs WHERE id = :id"
                        ),
                        {"id": job_id},
                    )
                ).one()
                assert row.locked_by is None
                assert row.attempts == attempt
                if attempt < 5:
                    assert reap_res.reclaimed_to_pending == 1
                    assert reap_res.moved_to_dead_letter == 0
                    assert row.status == OutboxJobStatus.PENDING.value
                    assert row.dead_lettered_at is None
                else:
                    assert reap_res.reclaimed_to_pending == 0
                    assert reap_res.moved_to_dead_letter == 1
                    assert row.status == OutboxJobStatus.DEAD_LETTER.value
                    assert row.dead_lettered_at == reap_time

        # Once DEAD_LETTER, subsequent worker polls do not claim the job again
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyOutboxRepository(uow.session)
            claimed_after_dlq = await repo.claim_pending_jobs(
                worker_id="healthy-worker",
                now=now + timedelta(hours=1),
                batch_size=10,
                lease_ttl_seconds=120,
            )
            assert claimed_after_dlq == []
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_worker_heartbeat_correlation_ops_and_metrics_end_to_end(
    outbox_migrated_db: Settings,
) -> None:
    """Verify PostgreSQL worker heartbeats, correlation propagation, ops endpoints, and /metrics."""
    from app.core.database import create_db_engine, create_session_factory
    from app.core.logging import bind_correlation_context
    from app.core.security import UserRole
    from app.main import create_app
    from app.modules.auth.dependencies import get_current_user
    from app.modules.auth.schemas import AuthenticatedUserResponse
    from app.worker import OutboxWorker
    from httpx import ASGITransport, AsyncClient

    metrics_secret = "pg-metrics-secret-token-at-least-32-chars!"
    pg_settings = Settings(
        app_name="grocery-commerce-test",
        app_env="local",
        outbox_poll_interval_seconds=0.05,
        worker_heartbeat_interval_seconds=15,
        worker_stale_threshold_seconds=60,
        worker_repeated_failure_threshold=5,
        metrics_enabled=True,
        metrics_auth_token=metrics_secret,
    )
    engine = create_db_engine(outbox_migrated_db)
    session_factory = create_session_factory(engine)
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    now = datetime.now(UTC)

    try:
        async with engine.begin() as conn:
            ids = await _seed_postgres_world(conn, now)

        # Enqueue one due outbox job with active correlation context
        corr_job_id = uuid4()
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyOutboxRepository(uow.session)
            with bind_correlation_context("corr-pg-trace-999"):
                inserted = await repo.enqueue_idempotent(
                    OutboxJobModel(
                        id=corr_job_id,
                        job_type=OutboxJobType.SEND_EMAIL.value,
                        dedupe_key=f"pg-corr-{corr_job_id}",
                        payload={
                            "event": "ORDER_CONFIRMED",
                            "order_id": str(uuid4()),
                            "order_number": "ORD-CORR-999",
                            "customer_id": str(ids["profile_id"]),
                            "total_amount": "19.95",
                        },
                        status=OutboxJobStatus.PENDING.value,
                        attempts=0,
                        max_attempts=5,
                        next_retry_at=now - timedelta(seconds=90),
                        created_at=now - timedelta(seconds=90),
                    )
                )
            assert inserted is True
            await uow.commit()

        # Verify persisted correlation_id & oldest pending age before processing
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyOutboxRepository(uow.session)
            stored_payload = await uow.session.scalar(
                text("SELECT payload FROM outbox_jobs WHERE id = :id"),
                {"id": corr_job_id},
            )
            assert isinstance(stored_payload, dict)
            assert stored_payload.get("correlation_id") == "corr-pg-trace-999"

            metrics_before = await repo.get_health_metrics(now=datetime.now(UTC))
            assert metrics_before.pending >= 1
            assert metrics_before.oldest_pending_age_seconds is not None
            assert metrics_before.oldest_pending_age_seconds >= 80.0

        email_spy = _PgSpyEmailDispatcher(delay=0.01)
        push_spy = _PgSpyPushDispatcher(invalid_token="invalid")
        processor = OutboxProcessorService(
            uow_factory=uow_factory,
            email_dispatcher=email_spy,
            push_dispatcher=push_spy,
            outbox_encryption_key=pg_settings.outbox_encryption_key,
            now_fn=lambda: datetime.now(UTC),
        )
        worker = OutboxWorker(
            processor=processor,
            settings=pg_settings,
            worker_id="pg-worker-1",
            session_factory=session_factory,
        )
        await worker.run_once(run_maintenance=False)
        assert len(email_spy.deliveries) == 1

        # Verify worker_heartbeats row persisted cleanly
        async with engine.connect() as conn:
            hb = (
                await conn.execute(
                    text(
                        "SELECT status, processed_count, consecutive_failures, last_success_at "
                        "FROM worker_heartbeats WHERE worker_id = :wid"
                    ),
                    {"wid": "pg-worker-1"},
                )
            ).one()
            assert hb.status == "STOPPED"
            assert hb.processed_count >= 1
            assert hb.consecutive_failures == 0
            assert hb.last_success_at is not None

        # Simulate active worker + stale worker row in PostgreSQL and inspect APIs + /metrics
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE worker_heartbeats SET status = 'RUNNING', "
                    "last_heartbeat_at = :fresh WHERE worker_id = 'pg-worker-1'"
                ),
                {"fresh": datetime.now(UTC)},
            )
            await conn.execute(
                text(
                    "INSERT INTO worker_heartbeats ("
                    "worker_id, worker_type, status, last_heartbeat_at, last_started_at, "
                    "consecutive_failures, processed_count, retry_count, failed_count"
                    ") VALUES ("
                    "'pg-worker-stale', 'outbox_worker', 'RUNNING', :stale_ts, :stale_ts, "
                    "6, 2, 1, 6)"
                ),
                {"stale_ts": datetime.now(UTC) - timedelta(minutes=10)},
            )

        app = create_app(settings=pg_settings)
        app.state.db_engine = engine
        app.state.session_factory = session_factory
        app.dependency_overrides[get_current_user] = lambda: AuthenticatedUserResponse(
            id=uuid4(),
            email="manager@store.ie",
            role=UserRole.STORE_MANAGER,
            is_active=True,
            email_verified_at=now,
            created_at=now,
        )
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            health_workers = await client.get("/health/workers")
            assert health_workers.status_code == 503
            assert health_workers.json()["stale_workers"] == 1

            ops_workers = await client.get("/api/v1/admin/ops/workers")
            assert ops_workers.status_code == 200
            assert ops_workers.json()["stale_worker_count"] == 1

            ops_outbox = await client.get("/api/v1/admin/ops/outbox")
            assert ops_outbox.status_code == 200
            assert ops_outbox.json()["sent"] >= 1
            assert ops_outbox.json()["max_worker_consecutive_failures"] == 6

            metrics_resp = await client.get(
                "/metrics",
                headers={"Authorization": f"Bearer {metrics_secret}"},
            )
            assert metrics_resp.status_code == 200
            assert 'worker_stale{worker_id="pg-worker-stale",worker_type="outbox_worker"} 1' in (
                metrics_resp.text
            )
            assert "metrics_db_scrape_success 1" in metrics_resp.text
        app.dependency_overrides.clear()
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_worker_independent_heartbeat_persists_during_slow_job(
    outbox_migrated_db: Settings,
) -> None:
    """Verify independent periodic heartbeats update PostgreSQL without advancing progress."""
    from app.core.database import create_db_engine, create_session_factory
    from app.modules.notifications.models import WorkerHeartbeatModel
    from app.worker import OutboxWorker, evaluate_worker_health

    pg_settings = Settings(
        app_name="grocery-commerce-test",
        app_env="local",
        outbox_poll_interval_seconds=0.02,
        outbox_execution_timeout_seconds=10.0,
        worker_heartbeat_interval_seconds=0.05,
        worker_stale_threshold_seconds=5,
        worker_shutdown_grace_seconds=5.0,
    )
    engine = create_db_engine(outbox_migrated_db)
    session_factory = create_session_factory(engine)
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    now = datetime.now(UTC)

    class _SlowPgEmailDispatcher:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.release = asyncio.Event()
            self.sent_count = 0

        async def send_email(
            self,
            *,
            to_email: str,
            subject: str,
            body_text: str,
            body_html: str | None = None,
        ) -> None:
            del to_email, subject, body_text, body_html
            self.started.set()
            await self.release.wait()
            self.sent_count += 1

    try:
        async with engine.begin() as conn:
            ids = await _seed_postgres_world(conn, now)

        job_id = uuid4()
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyOutboxRepository(uow.session)
            await repo.enqueue_idempotent(
                OutboxJobModel(
                    id=job_id,
                    job_type=OutboxJobType.SEND_EMAIL.value,
                    dedupe_key=f"pg-hb-slow-{job_id}",
                    payload={
                        "event": "ORDER_CONFIRMED",
                        "order_id": str(uuid4()),
                        "order_number": "ORD-HB-1",
                        "customer_id": str(ids["profile_id"]),
                        "total_amount": "12.50",
                    },
                    status=OutboxJobStatus.PENDING.value,
                    attempts=0,
                    max_attempts=5,
                    next_retry_at=now - timedelta(seconds=10),
                    created_at=now - timedelta(seconds=10),
                )
            )
            await uow.commit()

        dispatcher = _SlowPgEmailDispatcher()
        processor = OutboxProcessorService(
            uow_factory=uow_factory,
            email_dispatcher=dispatcher,
            push_dispatcher=_PgSpyPushDispatcher(invalid_token="invalid"),
            outbox_encryption_key=pg_settings.outbox_encryption_key,
            now_fn=lambda: datetime.now(UTC),
        )
        worker = OutboxWorker(
            processor=processor,
            settings=pg_settings,
            worker_id="pg-hb-worker",
            session_factory=session_factory,
        )

        worker_task = asyncio.create_task(worker.run_forever())
        try:
            await asyncio.wait_for(dispatcher.started.wait(), timeout=5.0)
            await asyncio.sleep(0.12)
            async with engine.connect() as conn:
                row_1 = (
                    await conn.execute(
                        text(
                            "SELECT status, current_operation, last_heartbeat_at, "
                            "last_progress_at, last_started_at, consecutive_failures, "
                            "processed_count, retry_count, failed_count, updated_at "
                            "FROM worker_heartbeats WHERE worker_id = :wid"
                        ),
                        {"wid": "pg-hb-worker"},
                    )
                ).one()
            await asyncio.sleep(0.12)
            async with engine.connect() as conn:
                row_2 = (
                    await conn.execute(
                        text(
                            "SELECT status, current_operation, last_heartbeat_at, "
                            "last_progress_at, last_started_at, consecutive_failures, "
                            "processed_count, retry_count, failed_count, updated_at "
                            "FROM worker_heartbeats WHERE worker_id = :wid"
                        ),
                        {"wid": "pg-hb-worker"},
                    )
                ).one()

            assert row_1.status == "RUNNING"
            assert row_2.status == "RUNNING"
            assert row_2.current_operation == "outbox.process_next_batch"
            assert row_2.last_heartbeat_at > row_1.last_heartbeat_at
            assert row_1.last_progress_at is None
            assert row_2.last_progress_at is None

            hb_model = WorkerHeartbeatModel(
                worker_id="pg-hb-worker",
                worker_type="outbox_worker",
                status=row_2.status,
                last_heartbeat_at=row_2.last_heartbeat_at,
                last_started_at=row_2.last_started_at - timedelta(seconds=10),
                last_progress_at=row_2.last_progress_at,
                consecutive_failures=row_2.consecutive_failures,
                processed_count=row_2.processed_count,
                retry_count=row_2.retry_count,
                failed_count=row_2.failed_count,
                updated_at=row_2.updated_at,
            )
            stalled_eval = evaluate_worker_health(
                hb_model,
                now=row_2.last_heartbeat_at + timedelta(seconds=1),
                stale_threshold_seconds=5,
                repeated_failure_threshold=5,
                has_due_pending_jobs=True,
            )
            assert stalled_eval.is_stale is True
            assert "HEARTBEAT_EXPIRED" not in stalled_eval.stale_reasons
            assert "PROGRESS_STALLED" in stalled_eval.stale_reasons
        finally:
            dispatcher.release.set()
            worker.request_stop()
            await asyncio.wait_for(worker_task, timeout=5.0)

        assert dispatcher.sent_count == 1
        async with engine.connect() as conn:
            final_row = (
                await conn.execute(
                    text(
                        "SELECT status, last_progress_at, processed_count "
                        "FROM worker_heartbeats WHERE worker_id = :wid"
                    ),
                    {"wid": "pg-hb-worker"},
                )
            ).one()
        assert final_row.status == "STOPPED"
        assert final_row.last_progress_at is not None
        assert final_row.processed_count >= 1
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_worker_strict_shutdown_deadline_preserves_recoverable_lease(
    outbox_migrated_db: Settings,
) -> None:
    """Verify strict shutdown deadline persists ERROR and leaves unfinished jobs recoverable."""
    from app.core.database import create_db_engine, create_session_factory
    from app.modules.notifications.schemas import WorkerLifecycleState
    from app.worker import OutboxWorker

    clock_offset_seconds = 0
    pg_settings = Settings(
        app_name="grocery-commerce-test",
        app_env="local",
        outbox_poll_interval_seconds=0.02,
        outbox_lease_ttl_seconds=1,
        outbox_execution_timeout_seconds=10.0,
        worker_heartbeat_interval_seconds=0.05,
        worker_shutdown_grace_seconds=0.15,
    )
    engine = create_db_engine(outbox_migrated_db)
    session_factory = create_session_factory(engine)
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    now = datetime.now(UTC)

    class _HungEmailDispatcher:
        def __init__(self) -> None:
            self.started = asyncio.Event()

        async def send_email(
            self,
            *,
            to_email: str,
            subject: str,
            body_text: str,
            body_html: str | None = None,
        ) -> None:
            del to_email, subject, body_text, body_html
            self.started.set()
            await asyncio.sleep(5.0)

    try:
        async with engine.begin() as conn:
            ids = await _seed_postgres_world(conn, now)

        job_id = uuid4()
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            repo = SqlAlchemyOutboxRepository(uow.session)
            await repo.enqueue_idempotent(
                OutboxJobModel(
                    id=job_id,
                    job_type=OutboxJobType.SEND_EMAIL.value,
                    dedupe_key=f"pg-deadline-{job_id}",
                    payload={
                        "event": "ORDER_CONFIRMED",
                        "order_id": str(uuid4()),
                        "order_number": "ORD-DEADLINE-1",
                        "customer_id": str(ids["profile_id"]),
                        "total_amount": "24.00",
                    },
                    status=OutboxJobStatus.PENDING.value,
                    attempts=0,
                    max_attempts=5,
                    next_retry_at=now - timedelta(seconds=10),
                    created_at=now - timedelta(seconds=10),
                )
            )
            await uow.commit()

        hung_dispatcher = _HungEmailDispatcher()
        hung_processor = OutboxProcessorService(
            uow_factory=uow_factory,
            email_dispatcher=hung_dispatcher,
            push_dispatcher=_PgSpyPushDispatcher(invalid_token="invalid"),
            outbox_encryption_key=pg_settings.outbox_encryption_key,
            now_fn=lambda: datetime.now(UTC) + timedelta(seconds=clock_offset_seconds),
        )
        worker = OutboxWorker(
            processor=hung_processor,
            settings=pg_settings,
            worker_id="pg-deadline-worker",
            session_factory=session_factory,
        )

        # Wait until send_email begins, then trigger stop with short grace deadline
        worker_task = asyncio.create_task(worker.run_forever())
        await asyncio.wait_for(hung_dispatcher.started.wait(), timeout=5.0)
        worker.request_stop()
        await asyncio.wait_for(worker_task, timeout=2.0)

        assert worker.shutdown_timed_out is True
        assert worker.state == WorkerLifecycleState.ERROR

        async with engine.connect() as conn:
            hb_row = (
                await conn.execute(
                    text("SELECT status, last_error FROM worker_heartbeats WHERE worker_id = :wid"),
                    {"wid": "pg-deadline-worker"},
                )
            ).one()
            job_row = (
                await conn.execute(
                    text("SELECT status, locked_by FROM outbox_jobs WHERE id = :jid"),
                    {"jid": job_id},
                )
            ).one()

        assert hb_row.status == "ERROR"
        assert "deadline" in (hb_row.last_error or "").lower()
        assert job_row.status == OutboxJobStatus.PROCESSING.value
        assert job_row.locked_by == "pg-deadline-worker"

        # Advance time past lease TTL so reaper recovers unfinished job for a healthy worker
        clock_offset_seconds = 10
        recovery_spy = _PgSpyEmailDispatcher(delay=0.01)
        recovery_processor = OutboxProcessorService(
            uow_factory=uow_factory,
            email_dispatcher=recovery_spy,
            push_dispatcher=_PgSpyPushDispatcher(invalid_token="invalid"),
            outbox_encryption_key=pg_settings.outbox_encryption_key,
            now_fn=lambda: datetime.now(UTC) + timedelta(seconds=clock_offset_seconds),
        )
        await recovery_processor.reap_stuck_leases()
        async with engine.connect() as conn:
            reaped_status = await conn.scalar(
                text("SELECT status FROM outbox_jobs WHERE id = :jid"),
                {"jid": job_id},
            )
        assert reaped_status == OutboxJobStatus.PENDING.value

        recovery_worker = OutboxWorker(
            processor=recovery_processor,
            settings=pg_settings,
            worker_id="pg-recovery-worker",
            session_factory=session_factory,
        )
        await recovery_worker.run_once(run_maintenance=False)
        assert len(recovery_spy.deliveries) == 1
        async with engine.connect() as conn:
            final_status = await conn.scalar(
                text("SELECT status FROM outbox_jobs WHERE id = :jid"),
                {"jid": job_id},
            )
        assert final_status == OutboxJobStatus.SENT.value
    finally:
        await engine.dispose()
