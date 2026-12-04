from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.delivery.dependencies import get_delivery_service
from app.modules.delivery.service import DeliveryService
from app.modules.orders.models import DeliveryFulfilmentStatus, OrderStatus
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService
from tests.unit.test_delivery_service import _MemoryDeliveryRepo, _seed_packed_delivery_order
from tests.unit.test_orders_service import _OrdersMemoryState, _OrdersSnapshotUoW


def _build_deliveries_app(
    state: _OrdersMemoryState,
    users: dict[UUID, UserModel],
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    svc = DeliveryService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        repo_factory=lambda _s: _MemoryDeliveryRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_delivery_service] = lambda: svc
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings


@pytest.mark.api
async def test_admin_deliveries_rbac_manifest_dispatch_and_complete_api() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id = _seed_packed_delivery_order(state, status=OrderStatus.PACKED)
    cust_id = next(iter(state.profiles.values())).user_id
    picker_id = uuid4()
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
            email="driver@store.ie",
            password_hash="h",
            role=UserRole.PICKER_STAFF.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    }

    app, settings = _build_deliveries_app(state, users)
    cust_token = create_access_token(
        subject=str(cust_id), role=UserRole.CUSTOMER, settings=settings
    )
    picker_token = create_access_token(
        subject=str(picker_id), role=UserRole.PICKER_STAFF, settings=settings
    )
    slot_id = state.orders[order_id].slot_id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Unauthenticated -> 401; Customer -> 403
        assert (await client.get("/api/v1/admin/deliveries/manifest")).status_code == 401
        assert (
            await client.get(
                "/api/v1/admin/deliveries/manifest",
                headers={"Authorization": f"Bearer {cust_token}"},
            )
        ).status_code == 403

        # Manifest retrieval
        manifest = await client.get(
            f"/api/v1/admin/deliveries/manifest?slot_id={slot_id}",
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert manifest.status_code == 200
        assert manifest.json()["total"] == 1
        assert manifest.json()["items"][0]["order_id"] == str(order_id)

        # Complete before dispatch rejected (409)
        early_complete = await client.patch(
            f"/api/v1/admin/deliveries/{order_id}/complete",
            json={"outcome": "DELIVERED"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert early_complete.status_code == 409

        # Dispatch -> OUT_FOR_DELIVERY
        dispatched = await client.patch(
            f"/api/v1/admin/deliveries/{order_id}/dispatch",
            json={"driver_name": "Sean Gallagher"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert dispatched.status_code == 200
        assert dispatched.json()["status"] == OrderStatus.OUT_FOR_DELIVERY.value
        assert (
            dispatched.json()["delivery_fulfilment"]["status"]
            == DeliveryFulfilmentStatus.OUT_FOR_DELIVERY.value
        )

        # Complete -> DELIVERED
        completed = await client.patch(
            f"/api/v1/admin/deliveries/{order_id}/complete",
            json={"outcome": "DELIVERED", "reason": "Left with customer"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert completed.status_code == 200
        assert completed.json()["status"] == OrderStatus.DELIVERED.value
        assert (
            completed.json()["delivery_fulfilment"]["status"]
            == DeliveryFulfilmentStatus.DELIVERED.value
        )
        attempts = completed.json()["delivery_fulfilment"]["attempts"]
        assert len(attempts) == 1
        assert attempts[0]["attempt_number"] == 1
        assert attempts[0]["driver_name"] == "Sean Gallagher"
        assert attempts[0]["outcome"] == "DELIVERED"
