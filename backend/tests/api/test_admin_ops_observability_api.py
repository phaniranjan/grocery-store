from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service, get_current_user
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.notifications.models import OutboxJobModel, WorkerHeartbeatModel
from app.modules.notifications.schemas import OutboxHealthMetrics
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService


def _make_actor(role: UserRole) -> AuthenticatedUserResponse:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    return AuthenticatedUserResponse(
        id=uuid4(),
        email=f"{role.value.lower()}@store.ie",
        role=role,
        is_active=True,
        email_verified_at=now,
        created_at=now,
    )


@pytest.mark.api
async def test_admin_ops_endpoints_enforce_store_manager_rbac(test_settings: Settings) -> None:
    app = create_app(settings=test_settings)
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService({})
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        for path in ("/api/v1/admin/ops/workers", "/api/v1/admin/ops/outbox"):
            assert (await client.get(path)).status_code == 401

        for role in (UserRole.CUSTOMER, UserRole.PICKER_STAFF):
            app.dependency_overrides[get_current_user] = lambda r=role: _make_actor(r)
            for path in ("/api/v1/admin/ops/workers", "/api/v1/admin/ops/outbox"):
                resp = await client.get(path)
                assert resp.status_code == 403
    app.dependency_overrides.clear()


@pytest.mark.api
async def test_admin_ops_workers_and_outbox_visibility(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    app = create_app(settings=test_settings)
    app.dependency_overrides[get_current_user] = lambda: _make_actor(UserRole.STORE_MANAGER)

    class _FakeOpsRepo:
        def __init__(self, _session: object) -> None:
            pass

        async def list_worker_heartbeats(self) -> list[WorkerHeartbeatModel]:
            return [
                WorkerHeartbeatModel(
                    worker_id="worker-ok:1",
                    worker_type="outbox_worker",
                    status="RUNNING",
                    current_operation="outbox.process_next_batch",
                    last_heartbeat_at=now - timedelta(seconds=8),
                    last_started_at=now - timedelta(hours=2),
                    last_success_at=now - timedelta(seconds=8),
                    last_progress_at=now - timedelta(seconds=8),
                    last_operation="outbox.process_next_batch",
                    last_error=None,
                    consecutive_failures=0,
                    processed_count=42,
                    retry_count=2,
                    failed_count=0,
                    last_duration_ms=11.4,
                    updated_at=now - timedelta(seconds=8),
                ),
                WorkerHeartbeatModel(
                    worker_id="worker-stale:2",
                    worker_type="outbox_worker",
                    status="RUNNING",
                    current_operation=None,
                    last_heartbeat_at=now - timedelta(seconds=240),
                    last_started_at=now - timedelta(hours=3),
                    last_success_at=now - timedelta(seconds=240),
                    last_progress_at=now - timedelta(seconds=240),
                    last_operation="outbox.process_next_batch",
                    last_error="Transient SES error",
                    consecutive_failures=5,
                    processed_count=7,
                    retry_count=4,
                    failed_count=5,
                    last_duration_ms=80.0,
                    updated_at=now - timedelta(seconds=240),
                ),
            ]

        async def has_due_pending_outbox_jobs(self, *, now: datetime) -> bool:
            _ = now
            return True

        async def get_health_metrics(self, *, now: datetime) -> OutboxHealthMetrics:
            return OutboxHealthMetrics(
                pending=3,
                processing=1,
                sent=42,
                dead_letter=1,
                stuck_processing=0,
                oldest_pending_created_at=now - timedelta(seconds=135),
                oldest_pending_age_seconds=135.0,
                last_success_at=now - timedelta(seconds=8),
            )

        async def list_recent_dead_letter_jobs(self, *, limit: int = 20) -> list[OutboxJobModel]:
            _ = limit
            return [
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key="order_confirmed:1",
                    payload={"secret_pii": "should-never-appear-in-ops-response"},
                    status="DEAD_LETTER",
                    attempts=5,
                    max_attempts=5,
                    next_retry_at=now - timedelta(minutes=10),
                    dead_lettered_at=now - timedelta(minutes=10),
                    last_error="SES rate limit exceeded",
                    created_at=now - timedelta(minutes=20),
                )
            ]

    class _FakeUow:
        session = SimpleNamespace()

        async def __aenter__(self) -> "_FakeUow":
            return self

        async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
            return None

    import app.api.v1.ops as ops_api

    monkeypatch.setattr(ops_api, "SqlAlchemyUnitOfWork", lambda _sf: _FakeUow())
    monkeypatch.setattr(ops_api, "SqlAlchemyOutboxRepository", _FakeOpsRepo)
    monkeypatch.setattr(ops_api, "_utc_now", lambda: now)
    app.state.session_factory = object()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        workers_resp = await client.get(
            "/api/v1/admin/ops/workers",
            headers={"X-Correlation-ID": "corr-ops-1"},
        )
        outbox_resp = await client.get(
            "/api/v1/admin/ops/outbox",
            headers={"X-Correlation-ID": "corr-ops-2"},
        )

    assert workers_resp.status_code == 200
    assert workers_resp.headers["X-Correlation-ID"] == "corr-ops-1"
    w_body = workers_resp.json()
    assert w_body["status"] == "degraded"
    assert w_body["active_worker_count"] == 2
    assert w_body["stale_worker_count"] == 1
    assert w_body["workers"][1]["worker_id"] == "worker-stale:2"
    assert w_body["workers"][1]["is_stale"] is True
    assert "HEARTBEAT_EXPIRED" in w_body["workers"][1]["stale_reasons"]
    assert "REPEATED_FAILURES" in w_body["workers"][1]["stale_reasons"]

    assert outbox_resp.status_code == 200
    o_body = outbox_resp.json()
    assert o_body["pending"] == 3
    assert o_body["dead_letter"] == 1
    assert o_body["oldest_pending_age_seconds"] == 135.0
    assert o_body["total_worker_retries"] == 6
    assert o_body["total_worker_failures"] == 5
    assert o_body["max_worker_consecutive_failures"] == 5
    assert len(o_body["recent_dead_letter_jobs"]) == 1
    assert "should-never-appear-in-ops-response" not in outbox_resp.text
    _ = SqlAlchemyUnitOfWork
    app.dependency_overrides.clear()
