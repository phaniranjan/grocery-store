from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.catalogue.models import PricingUnit
from app.modules.purchasing.dependencies import get_purchasing_service
from app.modules.purchasing.service import PurchasingService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.unit.test_purchasing_service import (
    _FakeUoW,
    _MemoryAuditRepo,
    _MemoryInventoryRepo,
    _MemoryPurchasingRepo,
    _MemoryPurchasingState,
    _seed_state,
)


class _MemoryAuthService:
    def __init__(self, users: dict[UUID, UserModel]) -> None:
        self._users = users

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        user = self._users[user_id]
        return AuthenticatedUserResponse(
            id=user.id,
            email=user.email,
            role=UserRole(user.role),
            is_active=user.is_active,
            email_verified_at=None,
            created_at=user.created_at,
        )


def _build_api_app(
    state: _MemoryPurchasingState, users: dict[UUID, UserModel]
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    service = PurchasingService(
        uow_factory=lambda: _FakeUoW(state),  # type: ignore[arg-type, return-value]
        repo_factory=lambda s: _MemoryPurchasingRepo(s),
        inventory_repo_factory=lambda s: _MemoryInventoryRepo(s),  # type: ignore[arg-type, return-value]
        audit_repo_factory=lambda s: _MemoryAuditRepo(s),
        clock=lambda: state.now,
    )
    app.dependency_overrides[get_purchasing_service] = lambda: service
    app.dependency_overrides[get_auth_service] = lambda: _MemoryAuthService(users)
    return app, settings


@pytest.mark.api
async def test_purchasing_api_rbac_and_workflow() -> None:
    state, mgr_id, p_milk, _ = _seed_state()
    now = datetime.now(UTC)
    customer_id = uuid4()
    picker_id = uuid4()
    admin_id = uuid4()
    state.users[admin_id] = "admin@grocerystore.ie"

    users = {
        customer_id: UserModel(
            id=customer_id,
            email="customer@grocerystore.ie",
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
        mgr_id: UserModel(
            id=mgr_id,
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

    app, settings = _build_api_app(state, users)

    def _headers(uid: UUID, role: UserRole) -> dict[str, str]:
        token = create_access_token(
            subject=str(uid),
            role=role,
            settings=settings,
            now=now,
            expires_delta=timedelta(minutes=15),
        )
        return {"Authorization": f"Bearer {token}"}

    customer_h = _headers(customer_id, UserRole.CUSTOMER)
    picker_h = _headers(picker_id, UserRole.PICKER_STAFF)
    manager_h = _headers(mgr_id, UserRole.STORE_MANAGER)
    admin_h = _headers(admin_id, UserRole.ADMIN)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Unauthenticated rejected
        assert (await client.get("/api/v1/admin/suppliers")).status_code == 401
        assert (await client.get("/api/v1/admin/purchase-orders")).status_code == 401

        # Create supplier + map MILK-1L as STORE_MANAGER
        sup_resp = await client.post(
            "/api/v1/admin/suppliers",
            headers=manager_h,
            json={"code": "SUP-VAL", "name": "Valley Produce", "lead_time_days": 2},
        )
        assert sup_resp.status_code == 201
        sup_id = sup_resp.json()["id"]

        map_resp = await client.put(
            f"/api/v1/admin/suppliers/{sup_id}/products",
            headers=manager_h,
            json={
                "product_id": str(p_milk),
                "supplier_sku": "VAL-MILK",
                "unit_cost_excl_vat": "1.35",
                "min_order_qty": "6",
                "is_preferred": True,
            },
        )
        assert map_resp.status_code == 200
        assert map_resp.json()["products"][0]["pricing_unit"] == PricingUnit.UNIT.value

        # Draft PO + Submit as ADMIN
        po_resp = await client.post(
            "/api/v1/admin/purchase-orders",
            headers=admin_h,
            json={
                "supplier_id": sup_id,
                "items": [{"product_id": str(p_milk), "ordered_qty": "20"}],
            },
        )
        assert po_resp.status_code == 201
        po_id = po_resp.json()["id"]
        po_item_id = po_resp.json()["items"][0]["id"]

        submit_resp = await client.post(
            f"/api/v1/admin/purchase-orders/{po_id}/submit",
            headers=manager_h,
        )
        assert submit_resp.status_code == 200
        assert submit_resp.json()["status"] == "SUBMITTED"

        # CUSTOMER & PICKER_STAFF denied across EVERY supplier, PO, and receiving endpoint
        for denied_h in (customer_h, picker_h):
            assert (
                await client.get("/api/v1/admin/suppliers", headers=denied_h)
            ).status_code == 403
            assert (
                await client.post(
                    "/api/v1/admin/suppliers",
                    headers=denied_h,
                    json={"code": "BAD", "name": "Bad"},
                )
            ).status_code == 403
            assert (
                await client.get("/api/v1/admin/purchase-orders", headers=denied_h)
            ).status_code == 403
            assert (
                await client.get(f"/api/v1/admin/purchase-orders/{po_id}", headers=denied_h)
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/admin/purchase-orders/{po_id}/receive",
                    headers={**denied_h, "Idempotency-Key": "picker-attempt"},
                    json={"items": [{"purchase_order_item_id": po_item_id, "accepted_qty": "5"}]},
                )
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/admin/purchase-orders/{po_id}/close-short",
                    headers=denied_h,
                    json={"reason": "No permissions"},
                )
            ).status_code == 403

        # Receiving without Idempotency-Key -> 422
        no_key_resp = await client.post(
            f"/api/v1/admin/purchase-orders/{po_id}/receive",
            headers=manager_h,
            json={"items": [{"purchase_order_item_id": po_item_id, "accepted_qty": "15"}]},
        )
        assert no_key_resp.status_code == 422
        assert no_key_resp.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"

        # Receive 15 accepted, 2 damaged -> PARTIALLY_RECEIVED
        rec_resp = await client.post(
            f"/api/v1/admin/purchase-orders/{po_id}/receive",
            headers={**manager_h, "Idempotency-Key": "api-grn-1"},
            json={
                "items": [
                    {
                        "purchase_order_item_id": po_item_id,
                        "accepted_qty": "15",
                        "damaged_qty": "2",
                    }
                ]
            },
        )
        assert rec_resp.status_code == 200
        body = rec_resp.json()
        assert body["replayed"] is False
        assert body["purchase_order"]["status"] == "PARTIALLY_RECEIVED"
        assert Decimal(body["purchase_order"]["items"][0]["outstanding_qty"]) == Decimal("5.000")

        # Close short as ADMIN -> RECEIVED
        close_resp = await client.post(
            f"/api/v1/admin/purchase-orders/{po_id}/close-short",
            headers=admin_h,
            json={"reason": "Supplier short-shipped final 5 units"},
        )
        assert close_resp.status_code == 200
        assert close_resp.json()["status"] == "RECEIVED"
        assert Decimal(close_resp.json()["items"][0]["short_closed_qty"]) == Decimal("5.000")
