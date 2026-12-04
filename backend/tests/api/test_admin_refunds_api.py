from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.payments.dependencies import get_admin_refund_service
from app.modules.payments.models import PaymentStatus, RefundModel, RefundStatus
from app.modules.payments.refund_service import AdminRefundService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService
from tests.unit.test_admin_refund_service import _seed_captured_order
from tests.unit.test_orders_service import (
    _MemoryOrdersRepo,
    _OrdersMemoryState,
    _OrdersSnapshotUoW,
)
from tests.unit.test_payments_service import _MockStripeGateway


def _build_admin_refunds_app(
    state: _OrdersMemoryState,
    users: dict[UUID, UserModel],
    gateway: _MockStripeGateway,
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    svc = AdminRefundService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_admin_refund_service] = lambda: svc
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings


@pytest.mark.api
async def test_admin_manual_refund_rbac_idempotency_and_cap_http_contract() -> None:
    now = datetime(2026, 12, 4, 17, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id, cust_id = _seed_captured_order(
        state,
        amount_captured=Decimal("50.00"),
        amount_refunded=Decimal("30.00"),
    )
    payment = state.payments[order_id]
    state.refunds.append(
        RefundModel(
            id=uuid4(),
            payment_id=payment.id,
            order_id=order_id,
            stripe_refund_id="re_prior_30",
            amount=Decimal("30.00"),
            reason="Initial short pick",
            status=RefundStatus.SUCCEEDED.value,
            created_at=now,
        )
    )

    picker_id = uuid4()
    manager_id = uuid4()
    admin_id = uuid4()
    users = {
        cust_id: UserModel(
            id=cust_id,
            email="cust@example.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        picker_id: UserModel(
            id=picker_id,
            email="picker@store.ie",
            password_hash="h",
            role=UserRole.PICKER_STAFF.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        manager_id: UserModel(
            id=manager_id,
            email="manager@store.ie",
            password_hash="h",
            role=UserRole.STORE_MANAGER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        admin_id: UserModel(
            id=admin_id,
            email="admin@store.ie",
            password_hash="h",
            role=UserRole.ADMIN.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    }

    gateway = _MockStripeGateway()
    app, settings = _build_admin_refunds_app(state, users, gateway)
    cust_tok = create_access_token(subject=str(cust_id), role=UserRole.CUSTOMER, settings=settings)
    picker_tok = create_access_token(
        subject=str(picker_id), role=UserRole.PICKER_STAFF, settings=settings
    )
    mgr_tok = create_access_token(
        subject=str(manager_id), role=UserRole.STORE_MANAGER, settings=settings
    )
    admin_tok = create_access_token(subject=str(admin_id), role=UserRole.ADMIN, settings=settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (
            await client.post(
                f"/api/v1/admin/orders/{order_id}/refunds",
                json={"amount": "15.00", "reason": "Damaged"},
            )
        ).status_code == 401

        assert (
            await client.post(
                f"/api/v1/admin/orders/{order_id}/refunds",
                headers={"Authorization": f"Bearer {cust_tok}", "Idempotency-Key": "k-cust"},
                json={"amount": "15.00", "reason": "Damaged"},
            )
        ).status_code == 403

        picker_resp = await client.post(
            f"/api/v1/admin/orders/{order_id}/refunds",
            headers={"Authorization": f"Bearer {picker_tok}", "Idempotency-Key": "k-pick"},
            json={"amount": "15.00", "reason": "Damaged"},
        )
        assert picker_resp.status_code == 403
        assert picker_resp.json()["error"]["code"] == "INSUFFICIENT_PERMISSIONS"

        missing_idem = await client.post(
            f"/api/v1/admin/orders/{order_id}/refunds",
            headers={"Authorization": f"Bearer {mgr_tok}"},
            json={"amount": "15.00", "reason": "Damaged"},
        )
        assert missing_idem.status_code == 422
        assert missing_idem.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

        ok1 = await client.post(
            f"/api/v1/admin/orders/{order_id}/refunds",
            headers={"Authorization": f"Bearer {mgr_tok}", "Idempotency-Key": "k-mgr-15"},
            json={"amount": "15.00", "reason": "Damaged produce"},
        )
        assert ok1.status_code == 201
        body1 = ok1.json()
        assert body1["amount"] == "15.00"
        assert body1["amount_refunded"] == "45.00"
        assert body1["payment_status"] == PaymentStatus.PARTIALLY_REFUNDED.value

        # Replay returns cached 201 response without double refund
        replay = await client.post(
            f"/api/v1/admin/orders/{order_id}/refunds",
            headers={"Authorization": f"Bearer {mgr_tok}", "Idempotency-Key": "k-mgr-15"},
            json={"amount": "15.00", "reason": "Damaged produce"},
        )
        assert replay.status_code == 201
        assert replay.json()["refund_id"] == body1["refund_id"]
        assert gateway.refund_calls == 1

        # Second 15.00 refund exceeds captured 50.00 -> 422 REFUND_EXCEEDS_CAPTURED_AMOUNT
        over = await client.post(
            f"/api/v1/admin/orders/{order_id}/refunds",
            headers={"Authorization": f"Bearer {admin_tok}", "Idempotency-Key": "k-adm-over"},
            json={"amount": "15.00", "reason": "Over cap"},
        )
        assert over.status_code == 422
        assert over.json()["error"]["code"] == "REFUND_EXCEEDS_CAPTURED_AMOUNT"
