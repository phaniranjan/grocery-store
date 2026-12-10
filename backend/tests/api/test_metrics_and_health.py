from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.config import Settings
from app.core.exceptions import NotFoundError
from app.core.security import UserRole
from app.main import create_app
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.notifications.models import WorkerHeartbeatModel
from app.modules.notifications.schemas import OutboxHealthMetrics
from app.modules.orders.dependencies import get_orders_service
from httpx import ASGITransport, AsyncClient


def _make_customer() -> AuthenticatedUserResponse:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    return AuthenticatedUserResponse(
        id=uuid4(),
        email="customer@store.ie",
        role=UserRole.CUSTOMER,
        is_active=True,
        email_verified_at=now,
        created_at=now,
    )


def test_metrics_auth_token_required_in_staging_and_production() -> None:
    # Local development runs cleanly without METRICS_AUTH_TOKEN
    local = Settings(app_env="local")
    local.validate_production_integrations()

    staging = Settings(
        app_env="staging",
        media_storage_backend="s3",
        media_s3_bucket="grocery-staging-media",
        media_s3_region="eu-west-1",
        media_s3_access_key_id="AKIA_STAGE",
        media_s3_secret_access_key="stage-secret-value-at-least-16",
        media_s3_endpoint_url="https://s3.staging.example.com",
        metrics_auth_token="",
    )
    with pytest.raises(ValueError, match="METRICS_AUTH_TOKEN"):
        staging.validate_production_integrations()

    staging_valid = Settings(
        app_env="staging",
        media_storage_backend="s3",
        media_s3_bucket="grocery-staging-media",
        media_s3_region="eu-west-1",
        media_s3_access_key_id="AKIA_STAGE",
        media_s3_secret_access_key="stage-secret-value-at-least-16",
        media_s3_endpoint_url="https://s3.staging.example.com",
        metrics_auth_token="staging-metrics-token-at-least-32-chars",
    )
    staging_valid.validate_production_integrations()


@pytest.mark.api
async def test_metrics_endpoint_enforces_token_and_exposes_http_and_worker_prometheus(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_token = "metrics-bearer-secret-at-least-32-chars!"
    secured_settings = Settings(
        app_name="grocery-commerce-test",
        app_env="staging",
        media_storage_backend="s3",
        media_s3_bucket="grocery-staging-media",
        media_s3_region="eu-west-1",
        media_s3_access_key_id="AKIA_STAGE",
        media_s3_secret_access_key="stage-secret-value-at-least-16",
        media_s3_endpoint_url="https://s3.staging.example.com",
        metrics_auth_token=secret_token,
    )
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    app = create_app(settings=secured_settings)
    app.dependency_overrides[get_current_user] = _make_customer

    class _FakeMetricsRepo:
        def __init__(self, _session: object) -> None:
            pass

        async def get_health_metrics(self, *, now: datetime) -> OutboxHealthMetrics:
            return OutboxHealthMetrics(
                pending=4,
                processing=1,
                sent=15,
                dead_letter=2,
                stuck_processing=1,
                oldest_pending_created_at=now - timedelta(seconds=75),
                oldest_pending_age_seconds=75.0,
                last_success_at=now - timedelta(seconds=5),
            )

        async def list_worker_heartbeats(self) -> list[WorkerHeartbeatModel]:
            return [
                WorkerHeartbeatModel(
                    worker_id="worker-metrics:1",
                    worker_type="outbox_worker",
                    status="RUNNING",
                    last_heartbeat_at=now - timedelta(seconds=12),
                    last_started_at=now - timedelta(hours=1),
                    last_success_at=now - timedelta(seconds=12),
                    last_progress_at=now - timedelta(seconds=12),
                    consecutive_failures=1,
                    processed_count=20,
                    retry_count=3,
                    failed_count=1,
                    last_duration_ms=25.0,
                    updated_at=now - timedelta(seconds=12),
                )
            ]

        async def has_due_pending_outbox_jobs(self, *, now: datetime) -> bool:
            _ = now
            return True

    class _FakeUow:
        session = SimpleNamespace()

        async def __aenter__(self) -> "_FakeUow":
            return self

        async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
            return None

    import app.api.health as health_api

    monkeypatch.setattr(health_api, "SqlAlchemyUnitOfWork", lambda _sf: _FakeUow())
    monkeypatch.setattr(health_api, "SqlAlchemyOutboxRepository", _FakeMetricsRepo)
    monkeypatch.setattr(health_api, "_utc_now", lambda: now)
    app.state.session_factory = object()

    class _FakeOrdersSvc:
        async def get_customer_order_detail(self, *_args: object, **_kwargs: object) -> None:
            raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")

    app.dependency_overrides[get_orders_service] = lambda: _FakeOrdersSvc()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # Unauthenticated or wrong token rejected without leaking secret
        unauth = await client.get("/metrics")
        assert unauth.status_code == 401
        assert secret_token not in unauth.text

        wrong = await client.get("/metrics", headers={"Authorization": "Bearer wrong-token"})
        assert wrong.status_code == 401
        assert secret_token not in wrong.text

        # Generate sample traffic including a parameterized route and an unmatched path
        dynamic_order_id = uuid4()
        await client.get("/health/live")
        assert (await client.get(f"/api/v1/orders/{dynamic_order_id}")).status_code == 404
        assert (await client.get(f"/not-a-route/{uuid4()}")).status_code == 404

        ok = await client.get("/metrics", headers={"Authorization": f"Bearer {secret_token}"})

    assert ok.status_code == 200
    assert "text/plain" in ok.headers["Content-Type"]
    body = ok.text
    assert secret_token not in body
    assert "http_requests_total{" in body
    assert "http_request_duration_seconds_bucket{" in body
    assert 'http_errors_total{error_category="not_found"}' in body
    # Parameterized routes use route template and never embed raw UUIDs into labels
    assert str(dynamic_order_id) not in body
    assert 'route="/api/v1/orders/{order_id}"' in body
    assert 'route="unmatched"' in body
    assert 'outbox_jobs_total{status="pending"} 4' in body
    assert "outbox_oldest_pending_age_seconds 75.0" in body
    assert (
        'worker_items_processed_total{worker_id="worker-metrics:1",worker_type="outbox_worker"} 20'
        in body
    )
    assert (
        'worker_retries_total{worker_id="worker-metrics:1",worker_type="outbox_worker"} 3' in body
    )
    assert (
        'worker_failures_total{worker_id="worker-metrics:1",worker_type="outbox_worker"} 1' in body
    )
    assert (
        'worker_consecutive_failures{worker_id="worker-metrics:1",worker_type="outbox_worker"} 1'
        in body
    )
    app.dependency_overrides.clear()


@pytest.mark.api
async def test_health_workers_endpoint_separates_worker_freshness_from_api_liveness(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    app = create_app(settings=test_settings)
    rows: list[WorkerHeartbeatModel] = [
        WorkerHeartbeatModel(
            worker_id="w-1",
            worker_type="outbox_worker",
            status="RUNNING",
            last_heartbeat_at=now - timedelta(seconds=5),
            last_started_at=now - timedelta(minutes=10),
            last_success_at=now - timedelta(seconds=5),
            last_progress_at=now - timedelta(seconds=5),
            last_error="Sensitive error PostgreSQL postgres://u:SuperPass@db:5432/x",
            consecutive_failures=0,
            processed_count=5,
            retry_count=0,
            failed_count=0,
            updated_at=now - timedelta(seconds=5),
        )
    ]

    class _FakeHealthRepo:
        def __init__(self, _session: object) -> None:
            pass

        async def list_worker_heartbeats(self) -> list[WorkerHeartbeatModel]:
            return rows

        async def has_due_pending_outbox_jobs(self, *, now: datetime) -> bool:
            _ = now
            return False

    class _FakeUow:
        session = SimpleNamespace()

        async def __aenter__(self) -> "_FakeUow":
            return self

        async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
            return None

    import app.api.health as health_api

    monkeypatch.setattr(health_api, "SqlAlchemyUnitOfWork", lambda _sf: _FakeUow())
    monkeypatch.setattr(health_api, "SqlAlchemyOutboxRepository", _FakeHealthRepo)
    monkeypatch.setattr(health_api, "_utc_now", lambda: now)
    app.state.session_factory = object()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        healthy = await client.get("/health/workers")
        assert healthy.status_code == 200
        assert healthy.json()["status"] == "ok"
        assert healthy.json()["active_workers"] == 1
        assert healthy.json()["stale_workers"] == 0
        assert "SuperPass" not in healthy.text

        # Stale worker returns 503 while /health/live remains 200
        rows[0].last_heartbeat_at = now - timedelta(seconds=200)
        stale = await client.get("/health/workers")
        assert stale.status_code == 503
        assert stale.json()["status"] == "degraded"
        assert stale.json()["stale_workers"] == 1
        assert (await client.get("/health/live")).status_code == 200
