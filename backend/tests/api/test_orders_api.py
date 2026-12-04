from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.inventory.models import InventoryItemModel
from app.modules.orders.dependencies import get_orders_service
from app.modules.orders.models import OrderStatus, PickStatus
from app.modules.orders.service import OrdersService
from app.modules.payments.models import PaymentStatus
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService
from tests.unit.test_checkout_service import _seed_checkout_world
from tests.unit.test_orders_service import (
    _MemoryOrdersRepo,
    _OrdersMemoryState,
    _OrdersSnapshotUoW,
    _RecordingStripeGateway,
    _seed_confirmed_order,
)


def _build_orders_app(
    state: _OrdersMemoryState,
    users: dict[UUID, UserModel],
) -> tuple[FastAPI, Settings, _RecordingStripeGateway]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    gw = _RecordingStripeGateway()
    svc = OrdersService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_orders_service] = lambda: svc
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings, gw


@pytest.mark.api
async def test_customer_and_admin_orders_rbac_idor_picking_and_cancel_api() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    cust_user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, item_a_id, item_b_id = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    other_cust_id = uuid4()
    picker_id = uuid4()
    users = {
        cust_user_id: UserModel(
            id=cust_user_id,
            email="shopper@example.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        other_cust_id: UserModel(
            id=other_cust_id,
            email="other@example.ie",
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
    }
    sub_id = uuid4()
    cat_id = next(iter(state.categories.keys()))
    tax_id = next(iter(state.tax_categories.keys()))
    state.products[sub_id] = ProductModel(
        id=sub_id,
        category_id=cat_id,
        tax_category_id=tax_id,
        sku="ALT-MILK",
        name="Alt Milk 2L",
        slug="alt-milk-2l",
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="each",
        unit_price_incl_vat=Decimal("4.00"),
        deposit_amount_eur=Decimal("0.00"),
        is_active=True,
    )
    state.inventory[sub_id] = InventoryItemModel(
        product_id=sub_id,
        on_hand_qty=Decimal("8.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("1.000"),
        version=1,
        updated_at=now,
    )

    app, settings, gw = _build_orders_app(state, users)
    cust_token = create_access_token(
        subject=str(cust_user_id), role=UserRole.CUSTOMER, settings=settings
    )
    other_token = create_access_token(
        subject=str(other_cust_id), role=UserRole.CUSTOMER, settings=settings
    )
    picker_token = create_access_token(
        subject=str(picker_id), role=UserRole.PICKER_STAFF, settings=settings
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Unauthenticated rejected
        assert (await client.get("/api/v1/orders")).status_code == 401

        # Customer sees own order list & detail; other customer gets 404 (IDOR)
        list_resp = await client.get(
            "/api/v1/orders", headers={"Authorization": f"Bearer {cust_token}"}
        )
        assert list_resp.status_code == 200
        assert list_resp.json()["total"] == 1
        assert list_resp.json()["items"][0]["id"] == str(order_id)

        assert (
            await client.get(
                f"/api/v1/orders/{order_id}", headers={"Authorization": f"Bearer {other_token}"}
            )
        ).status_code == 404

        # Customer forbidden from admin routes
        admin_forbidden = await client.get(
            "/api/v1/admin/orders", headers={"Authorization": f"Bearer {cust_token}"}
        )
        assert admin_forbidden.status_code == 403

        # Picker filters admin orders, starts picking, picks/subs, packs with adjustment refund
        admin_list = await client.get(
            f"/api/v1/admin/orders?status=CONFIRMED&slot_id={deliv_slot_id}",
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert admin_list.status_code == 200
        assert admin_list.json()["total"] == 1

        start_pick = await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"to_status": "PICKING", "reason": "Picker assigned"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert start_pick.status_code == 200
        assert start_pick.json()["status"] == OrderStatus.PICKING.value

        # Customer cannot self-cancel once PICKING
        late_cancel = await client.post(
            f"/api/v1/orders/{order_id}/cancel",
            headers={"Authorization": f"Bearer {cust_token}"},
        )
        assert late_cancel.status_code == 409

        pick_a = await client.post(
            f"/api/v1/admin/orders/{order_id}/items/{item_a_id}/pick",
            json={"action": "PICKED"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert pick_a.status_code == 200

        sub_b = await client.post(
            f"/api/v1/admin/orders/{order_id}/items/{item_b_id}/substitute",
            json={"substitute_product_id": str(sub_id), "reason": "Shelf empty"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert sub_b.status_code == 200

        packed = await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"to_status": "PACKED"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert packed.status_code == 200
        body = packed.json()
        assert body["status"] == OrderStatus.PACKED.value
        assert body["payment"]["status"] == PaymentStatus.PARTIALLY_REFUNDED.value
        assert Decimal(body["payment"]["amount_refunded"]) == Decimal("2.00")
        by_id = {row["id"]: row for row in body["items"]}
        assert by_id[str(item_a_id)]["pick_status"] == PickStatus.PICKED.value
        assert by_id[str(item_b_id)]["pick_status"] == PickStatus.SUBSTITUTED.value
        assert len(gw.refunds_created) == 1

        # PATCH /admin/orders/{id}/status must refuse advancing past PACKED
        blocked_dispatch = await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"to_status": "OUT_FOR_DELIVERY"},
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert blocked_dispatch.status_code == 409
        assert blocked_dispatch.json()["error"]["code"] == "INVALID_ORDER_STATE_TRANSITION"


@pytest.mark.api
async def test_customer_self_cancel_endpoint_returns_200_with_full_refund() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    cust_user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    state.slots[deliv_slot_id].cutoff_at = now + timedelta(hours=3)
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    users = {
        cust_user_id: UserModel(
            id=cust_user_id,
            email="shopper@example.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
    }
    app, settings, _ = _build_orders_app(state, users)
    cust_token = create_access_token(
        subject=str(cust_user_id), role=UserRole.CUSTOMER, settings=settings
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.post(
            f"/api/v1/orders/{order_id}/cancel",
            headers={"Authorization": f"Bearer {cust_token}"},
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == OrderStatus.CANCELLED.value
        assert payload["payment"]["status"] == PaymentStatus.REFUNDED.value
