from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.collection.dependencies import get_collection_service
from app.modules.collection.service import CollectionService
from app.modules.orders.models import CollectionFulfilmentStatus, OrderStatus
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService
from tests.unit.test_collection_service import (
    _MemoryCollectionRepo,
    _seed_packed_collection_order,
)
from tests.unit.test_orders_service import _OrdersMemoryState, _OrdersSnapshotUoW


def _build_collections_app(
    state: _OrdersMemoryState,
    users: dict[UUID, UserModel],
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    svc = CollectionService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        repo_factory=lambda _s: _MemoryCollectionRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_collection_service] = lambda: svc
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings


@pytest.mark.api
async def test_admin_collections_rbac_queue_ready_and_collect_api() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    order_id = _seed_packed_collection_order(state, pickup_code="H9K3M7", status=OrderStatus.PACKED)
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
            email="desk@store.ie",
            password_hash="h",
            role=UserRole.PICKER_STAFF.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    }

    app, settings = _build_collections_app(state, users)
    cust_token = create_access_token(
        subject=str(cust_id), role=UserRole.CUSTOMER, settings=settings
    )
    picker_token = create_access_token(
        subject=str(picker_id), role=UserRole.PICKER_STAFF, settings=settings
    )
    slot_id = state.orders[order_id].slot_id

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/api/v1/admin/collections")).status_code == 401
        assert (
            await client.get(
                "/api/v1/admin/collections",
                headers={"Authorization": f"Bearer {cust_token}"},
            )
        ).status_code == 403

        queue = await client.get(
            f"/api/v1/admin/collections?slot_id={slot_id}&pickup_code=h9k3m7",
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert queue.status_code == 200
        assert queue.json()["total"] == 1
        assert queue.json()["items"][0]["order_id"] == str(order_id)
        assert "pickup_code" not in queue.json()["items"][0]

        # Handover before ready rejected (409)
        early_collect = await client.post(
            f"/api/v1/admin/collections/{order_id}/collect",
            json={"pickup_code": "H9K3M7"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert early_collect.status_code == 409

        # Stage ready -> READY_FOR_COLLECTION
        ready = await client.patch(
            f"/api/v1/admin/collections/{order_id}/ready",
            json={"staging_zone": "Chiller B", "note": "Shelf 3"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert ready.status_code == 200
        assert ready.json()["status"] == OrderStatus.READY_FOR_COLLECTION.value
        assert (
            ready.json()["collection_fulfilment"]["status"]
            == CollectionFulfilmentStatus.READY.value
        )
        assert ready.json()["collection_fulfilment"]["staging_zone"] == "Chiller B"

        # Invalid pickup_code -> 422 INVALID_PICKUP_CODE
        bad_collect = await client.post(
            f"/api/v1/admin/collections/{order_id}/collect",
            json={"pickup_code": "BAD999"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert bad_collect.status_code == 422
        assert bad_collect.json()["error"]["code"] == "INVALID_PICKUP_CODE"

        # Valid handover -> COLLECTED
        collected = await client.post(
            f"/api/v1/admin/collections/{order_id}/collect",
            json={"pickup_code": "H9K3M7"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert collected.status_code == 200
        assert collected.json()["status"] == OrderStatus.COLLECTED.value
        assert (
            collected.json()["collection_fulfilment"]["status"]
            == CollectionFulfilmentStatus.COLLECTED.value
        )
        assert collected.json()["collection_fulfilment"]["verified_by_user_id"] == str(picker_id)
