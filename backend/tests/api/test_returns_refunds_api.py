from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.orders.dependencies import get_orders_service
from app.modules.orders.models import OrderStatus
from app.modules.orders.service import OrdersService
from app.modules.returns_refunds.dependencies import get_returns_refunds_service
from app.modules.returns_refunds.models import (
    RefundReasonCode,
    RefundRequestStatus,
    ReturnMethod,
    ReturnStatus,
)
from app.modules.returns_refunds.service import ReturnsRefundsService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_purchasing_api import _MemoryAuthService
from tests.unit.test_admin_refund_service import _RefundTestGateway
from tests.unit.test_returns_refunds_service import (
    _MemoryReturnsRefundsRepo,
    _ReturnsMemoryState,
    _ReturnsSnapshotUoW,
    _seed_delivered_order,
)


def _build_api_app(
    state: _ReturnsMemoryState,
    users: dict[UUID, UserModel],
    gateway: _RefundTestGateway,
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    svc = ReturnsRefundsService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: state.now,
    )
    orders_svc = OrdersService(
        uow_factory=lambda: _ReturnsSnapshotUoW(state),
        payment_gateway=gateway,
        repo_factory=lambda _s: _MemoryReturnsRefundsRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_returns_refunds_service] = lambda: svc
    app.dependency_overrides[get_orders_service] = lambda: orders_svc
    app.dependency_overrides[get_auth_service] = lambda: _MemoryAuthService(users)
    return app, settings


@pytest.mark.api
async def test_returns_refunds_api_rbac_idor_and_end_to_end_http_contracts() -> None:
    now = datetime.now(UTC)
    state = _ReturnsMemoryState(now)
    order_id, cust_user_id, _, order_items = _seed_delivered_order(
        state, amount_captured=Decimal("50.00"), order_status=OrderStatus.DELIVERED
    )
    other_cust_id = uuid4()
    picker_id = uuid4()
    manager_id = uuid4()
    admin_id = uuid4()

    users = {
        cust_user_id: UserModel(
            id=cust_user_id,
            email="cust@grocerystore.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        other_cust_id: UserModel(
            id=other_cust_id,
            email="other@grocerystore.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        picker_id: UserModel(
            id=picker_id,
            email="picker@grocerystore.ie",
            password_hash="h",
            role=UserRole.PICKER_STAFF.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        manager_id: UserModel(
            id=manager_id,
            email="manager@grocerystore.ie",
            password_hash="h",
            role=UserRole.STORE_MANAGER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        admin_id: UserModel(
            id=admin_id,
            email="admin@grocerystore.ie",
            password_hash="h",
            role=UserRole.ADMIN.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    }

    gateway = _RefundTestGateway()
    app, settings = _build_api_app(state, users, gateway)

    def _headers(uid: UUID, extra: dict[str, str] | None = None) -> dict[str, str]:
        tok = create_access_token(
            subject=str(uid),
            role=UserRole(users[uid].role),
            settings=settings,
            now=now,
            expires_delta=timedelta(minutes=15),
        )
        h = {"Authorization": f"Bearer {tok}"}
        if extra:
            h.update(extra)
        return h

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Existing OrderDetailResponse remains unchanged
        detail_resp = await client.get(
            f"/api/v1/orders/{order_id}",
            headers=_headers(cust_user_id),
        )
        assert detail_resp.status_code == 200
        detail_json = detail_resp.json()
        assert "refund_requests" not in detail_json
        assert "returns" not in detail_json

        # 2. Customer creates refund request & physical return; other customer gets 404 (IDOR)
        idor_resp = await client.post(
            f"/api/v1/orders/{order_id}/refund-requests",
            headers=_headers(other_cust_id),
            json={
                "reason_code": RefundReasonCode.DAMAGED_OR_SPOILED.value,
                "reason": "Not my order",
                "requested_amount": "5.00",
            },
        )
        assert idor_resp.status_code == 404

        rr_resp = await client.post(
            f"/api/v1/orders/{order_id}/refund-requests",
            headers=_headers(cust_user_id),
            json={
                "reason_code": RefundReasonCode.DAMAGED_OR_SPOILED.value,
                "reason": "Damaged tin",
                "requires_return": False,
                "requested_amount": "8.00",
            },
        )
        assert rr_resp.status_code == 201
        rr_id = rr_resp.json()["id"]

        ret_resp = await client.post(
            f"/api/v1/orders/{order_id}/returns",
            headers=_headers(cust_user_id),
            json={
                "return_method": ReturnMethod.IN_STORE_DROP_OFF.value,
                "reason": "Unopened surplus item",
                "items": [{"order_item_id": str(order_items[0].id), "requested_qty": "1"}],
            },
        )
        assert ret_resp.status_code == 201
        ret_id = ret_resp.json()["id"]
        ret_item_id = ret_resp.json()["items"][0]["id"]

        # 3. PICKER_STAFF and CUSTOMER strictly receive 403 on ALL admin endpoints
        for uid in (cust_user_id, picker_id):
            assert (
                await client.get("/api/v1/admin/refunds", headers=_headers(uid))
            ).status_code == 403
            assert (
                await client.get("/api/v1/admin/refund-requests", headers=_headers(uid))
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/admin/refund-requests/{rr_id}/approve",
                    headers=_headers(uid, {"Idempotency-Key": "k"}),
                    json={},
                )
            ).status_code == 403
            assert (
                await client.get("/api/v1/admin/returns", headers=_headers(uid))
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/admin/returns/{ret_id}/authorize",
                    headers=_headers(uid),
                    json={},
                )
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/admin/returns/{ret_id}/receive",
                    headers=_headers(uid, {"Idempotency-Key": "k"}),
                    json={"items": [{"return_item_id": ret_item_id, "received_qty": "1"}]},
                )
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/admin/returns/{ret_id}/inspect",
                    headers=_headers(uid, {"Idempotency-Key": "k"}),
                    json={
                        "items": [
                            {
                                "return_item_id": ret_item_id,
                                "restockable_qty": "1",
                                "damaged_qty": "0",
                                "disposed_qty": "0",
                            }
                        ]
                    },
                )
            ).status_code == 403

        # 4. STORE_MANAGER approves refund request -> REFUNDED + shows up in /admin/refunds ledger
        approve_resp = await client.post(
            f"/api/v1/admin/refund-requests/{rr_id}/approve",
            headers=_headers(manager_id, {"Idempotency-Key": "api-approve-1"}),
            json={"approved_amount": "8.00", "resolution_note": "Approved"},
        )
        assert approve_resp.status_code == 200
        assert approve_resp.json()["status"] == RefundRequestStatus.REFUNDED.value

        ledger_resp = await client.get("/api/v1/admin/refunds", headers=_headers(manager_id))
        assert ledger_resp.status_code == 200
        assert ledger_resp.json()["total"] == 1
        assert ledger_resp.json()["items"][0]["amount"] == "8.00"

        # 5. ADMIN authorizes, receives, and inspects physical return -> RETURN_RESTOCK
        assert (
            await client.post(
                f"/api/v1/admin/returns/{ret_id}/authorize",
                headers=_headers(admin_id),
                json={"note": "Drop off"},
            )
        ).status_code == 200
        assert (
            await client.post(
                f"/api/v1/admin/returns/{ret_id}/receive",
                headers=_headers(admin_id, {"Idempotency-Key": "api-rec-1"}),
                json={"items": [{"return_item_id": ret_item_id, "received_qty": "1"}]},
            )
        ).status_code == 200
        insp_resp = await client.post(
            f"/api/v1/admin/returns/{ret_id}/inspect",
            headers=_headers(admin_id, {"Idempotency-Key": "api-insp-1"}),
            json={
                "items": [
                    {
                        "return_item_id": ret_item_id,
                        "restockable_qty": "1",
                        "damaged_qty": "0",
                        "disposed_qty": "0",
                    }
                ],
                "inspection_notes": "Sealed pack",
            },
        )
        assert insp_resp.status_code == 200
        assert insp_resp.json()["status"] == ReturnStatus.INSPECTED.value
