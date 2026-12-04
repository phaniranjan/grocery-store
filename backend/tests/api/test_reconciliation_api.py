from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.payments.dependencies import get_reconciliation_service
from app.modules.payments.models import ReconciliationRunModel, ReconciliationRunStatus
from app.modules.payments.reconciliation_service import StripeReconciliationService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService
from tests.unit.test_reconciliation_service import (
    _FakeReconcileStripeGateway,
    _MemoryReconciliationRepo,
    _ReconcileMemoryState,
    _ReconcileSnapshotUoW,
)


def _build_reconciliation_app(
    state: _ReconcileMemoryState,
    users: dict[UUID, UserModel],
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    svc = StripeReconciliationService(
        uow_factory=lambda: _ReconcileSnapshotUoW(state),
        gateway=_FakeReconcileStripeGateway(),
        repo_factory=lambda _s: _MemoryReconciliationRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_reconciliation_service] = lambda: svc
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings


@pytest.mark.api
async def test_admin_reconciliation_report_rbac_filtering_and_pagination() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    state = _ReconcileMemoryState(now)

    w1_start = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    w2_start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    state.reconciliation_runs[(w1_start, w1_start + timedelta(days=1))] = ReconciliationRunModel(
        id=uuid4(),
        period_start=w1_start,
        period_end=w1_start + timedelta(days=1),
        stripe_net_eur=Decimal("100.00"),
        ledger_net_eur=Decimal("100.00"),
        discrepancy_count=0,
        discrepancies_json=[],
        summary_json={"auto_resolved_count": 0},
        status=ReconciliationRunStatus.MATCHED.value,
        started_at=w1_start + timedelta(days=1),
        completed_at=w1_start + timedelta(days=1, seconds=3),
        error_message=None,
        created_at=w1_start + timedelta(days=1),
    )
    state.reconciliation_runs[(w2_start, w2_start + timedelta(days=1))] = ReconciliationRunModel(
        id=uuid4(),
        period_start=w2_start,
        period_end=w2_start + timedelta(days=1),
        stripe_net_eur=Decimal("85.00"),
        ledger_net_eur=Decimal("100.00"),
        discrepancy_count=1,
        discrepancies_json=[{"type": "MISSING_LOCAL_REFUND", "amount_eur": "15.00"}],
        summary_json={"auto_resolved_count": 0},
        status=ReconciliationRunStatus.MISMATCH_FOUND.value,
        started_at=w2_start + timedelta(days=1),
        completed_at=w2_start + timedelta(days=1, seconds=4),
        error_message=None,
        created_at=w2_start + timedelta(days=1),
    )

    cust_id, picker_id, mgr_id = uuid4(), uuid4(), uuid4()
    users = {
        cust_id: UserModel(
            id=cust_id,
            email="c@example.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        picker_id: UserModel(
            id=picker_id,
            email="p@store.ie",
            password_hash="h",
            role=UserRole.PICKER_STAFF.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        mgr_id: UserModel(
            id=mgr_id,
            email="m@store.ie",
            password_hash="h",
            role=UserRole.STORE_MANAGER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    }

    app, settings = _build_reconciliation_app(state, users)
    cust_tok = create_access_token(subject=str(cust_id), role=UserRole.CUSTOMER, settings=settings)
    picker_tok = create_access_token(
        subject=str(picker_id), role=UserRole.PICKER_STAFF, settings=settings
    )
    mgr_tok = create_access_token(
        subject=str(mgr_id), role=UserRole.STORE_MANAGER, settings=settings
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/api/v1/admin/reports/reconciliation")).status_code == 401
        assert (
            await client.get(
                "/api/v1/admin/reports/reconciliation",
                headers={"Authorization": f"Bearer {cust_tok}"},
            )
        ).status_code == 403
        assert (
            await client.get(
                "/api/v1/admin/reports/reconciliation",
                headers={"Authorization": f"Bearer {picker_tok}"},
            )
        ).status_code == 403

        all_res = await client.get(
            "/api/v1/admin/reports/reconciliation",
            headers={"Authorization": f"Bearer {mgr_tok}"},
        )
        assert all_res.status_code == 200
        body = all_res.json()
        assert body["total"] == 2
        assert body["items"][0]["status"] == ReconciliationRunStatus.MISMATCH_FOUND.value
        assert body["items"][0]["discrepancies"][0]["type"] == "MISSING_LOCAL_REFUND"

        filtered = await client.get(
            "/api/v1/admin/reports/reconciliation?status=MATCHED&limit=10&offset=0",
            headers={"Authorization": f"Bearer {mgr_tok}"},
        )
        assert filtered.status_code == 200
        assert filtered.json()["total"] == 1
        assert filtered.json()["items"][0]["status"] == ReconciliationRunStatus.MATCHED.value
