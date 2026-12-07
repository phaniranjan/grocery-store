from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.money import to_stripe_cents
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.checkout.gateway import StripePaymentIntentSnapshot
from app.modules.inventory.models import InventoryItemModel
from app.modules.orders.dependencies import get_orders_service
from app.modules.orders.models import OrderStatus, PickStatus
from app.modules.orders.service import OrdersService
from app.modules.payments.dependencies import get_payment_lifecycle_service
from app.modules.payments.models import PaymentStatus
from app.modules.payments.service import PaymentLifecycleService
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
    pay_svc = PaymentLifecycleService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        gateway=gw,
        webhook_secret="whsec_api_orders_test_1234",
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_orders_service] = lambda: svc
    app.dependency_overrides[get_payment_lifecycle_service] = lambda: pay_svc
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
        order_number = admin_list.json()["items"][0]["order_number"]

        search_hit = await client.get(
            f"/api/v1/admin/orders?q={order_number[-6:]}",
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert search_hit.status_code == 200
        assert search_hit.json()["total"] == 1

        search_miss = await client.get(
            "/api/v1/admin/orders?q=NO-SUCH-ORDER-999",
            headers={"Authorization": f"Bearer {picker_token}"},
        )
        assert search_miss.status_code == 200
        assert search_miss.json()["total"] == 0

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


@pytest.mark.api
async def test_customer_order_sync_payment_endpoint_contract_idor_and_idempotency() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    cust_user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    # Put order & payment back into PENDING_PAYMENT to simulate post-Stripe-Elements state
    state.orders[order_id].status = OrderStatus.PENDING_PAYMENT.value
    payment = state.payments[order_id]
    payment.status = PaymentStatus.REQUIRES_PAYMENT.value
    payment.amount_captured = Decimal("0.00")
    for res in state.stock_reservations:
        if res.order_id == order_id:
            res.status = "ACTIVE"
            inv = state.inventory[res.product_id]
            inv.on_hand_qty += res.qty
            inv.reserved_qty += res.qty

    other_cust_id = uuid4()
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
    }
    app, settings, gw = _build_orders_app(state, users)
    cust_token = create_access_token(
        subject=str(cust_user_id), role=UserRole.CUSTOMER, settings=settings
    )
    other_token = create_access_token(
        subject=str(other_cust_id), role=UserRole.CUSTOMER, settings=settings
    )
    expected_cents = to_stripe_cents(state.orders[order_id].total_amount)
    gw.intents[payment.stripe_payment_intent_id] = StripePaymentIntentSnapshot(
        payment_intent_id=payment.stripe_payment_intent_id,
        status="processing",
        amount_cents=expected_cents,
        currency="EUR",
        order_id_metadata=str(order_id),
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        unauth = await client.post(f"/api/v1/orders/{order_id}/sync-payment")
        assert unauth.status_code == 401

        idor = await client.post(
            f"/api/v1/orders/{order_id}/sync-payment",
            headers={"Authorization": f"Bearer {other_token}"},
        )
        assert idor.status_code == 404

        # Processing stays PENDING_PAYMENT; forged browser body is ignored
        proc = await client.post(
            f"/api/v1/orders/{order_id}/sync-payment",
            json={"status": "CONFIRMED", "amount": "0.01"},
            headers={"Authorization": f"Bearer {cust_token}"},
        )
        assert proc.status_code == 200
        assert proc.json()["status"] == OrderStatus.PENDING_PAYMENT.value
        assert proc.json()["payment"]["status"] == PaymentStatus.AUTHORIZED.value

        # Server confirms only when Stripe reports succeeded with matching received amount
        gw.intents[payment.stripe_payment_intent_id] = StripePaymentIntentSnapshot(
            payment_intent_id=payment.stripe_payment_intent_id,
            status="succeeded",
            amount_cents=expected_cents,
            currency="EUR",
            order_id_metadata=str(order_id),
            amount_received_cents=expected_cents,
        )
        confirmed = await client.post(
            f"/api/v1/orders/{order_id}/sync-payment",
            headers={"Authorization": f"Bearer {cust_token}"},
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["status"] == OrderStatus.CONFIRMED.value
        assert confirmed.json()["payment"]["status"] == PaymentStatus.SUCCEEDED.value
        assert (
            Decimal(confirmed.json()["payment"]["amount_captured"])
            == state.orders[order_id].total_amount
        )

        # Idempotent repeat call keeps CONFIRMED
        repeat = await client.post(
            f"/api/v1/orders/{order_id}/sync-payment",
            headers={"Authorization": f"Bearer {cust_token}"},
        )
        assert repeat.status_code == 200
        assert repeat.json()["status"] == OrderStatus.CONFIRMED.value


@pytest.mark.api
async def test_local_payment_simulation_endpoint_guards_lifecycle_and_audit_logs() -> None:
    from app.modules.checkout.dependencies import get_checkout_service, get_payment_gateway
    from app.modules.checkout.gateway import LocalSimulatedPaymentGateway
    from app.modules.checkout.service import CheckoutService

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    cust_user_id, _addr, deliv_slot_id, coll_slot_id, prod_a_id, _pb = _seed_checkout_world(state)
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

    # 1. With enable_local_payment_simulation=False, config reports disabled & simulate returns 404
    from app.modules.checkout.gateway import DeferredPaymentGateway

    disabled_settings = Settings(app_env="local", enable_local_payment_simulation=False)
    disabled_app = create_app(disabled_settings)
    deferred_gw = DeferredPaymentGateway(app_env="local")
    disabled_orders_svc = OrdersService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=deferred_gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    disabled_pay_svc = PaymentLifecycleService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        gateway=deferred_gw,
        webhook_secret="whsec_local_disabled_1234",
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    disabled_app.dependency_overrides[get_orders_service] = lambda: disabled_orders_svc
    disabled_app.dependency_overrides[get_payment_lifecycle_service] = lambda: disabled_pay_svc
    disabled_app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    disabled_token = create_access_token(
        subject=str(cust_user_id), role=UserRole.CUSTOMER, settings=disabled_settings
    )
    async with AsyncClient(
        transport=ASGITransport(app=disabled_app), base_url="http://testserver"
    ) as client:
        cfg = await client.get(
            "/api/v1/checkout/config",
            headers={"Authorization": f"Bearer {disabled_token}"},
        )
        assert cfg.status_code == 200
        assert cfg.json()["local_simulation_enabled"] is False
        assert cfg.json()["payment_mode"] == "UNCONFIGURED"

        blocked = await client.post(
            f"/api/v1/orders/{uuid4()}/simulate-payment",
            json={"outcome": "succeeded"},
            headers={"Authorization": f"Bearer {disabled_token}"},
        )
        assert blocked.status_code == 404
        assert blocked.json()["error"]["code"] == "SIMULATION_DISABLED"

    # 2. Explicitly enabled in APP_ENV=local exercises full real checkout & confirmation lifecycle
    sim_settings = Settings(app_env="local", enable_local_payment_simulation=True)
    sim_app = create_app(sim_settings)
    sim_gw = LocalSimulatedPaymentGateway(
        app_env="local",
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    checkout_svc = CheckoutService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=sim_gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    orders_svc = OrdersService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=sim_gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    pay_svc = PaymentLifecycleService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        gateway=sim_gw,
        webhook_secret="whsec_local_sim_1234",
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    sim_app.dependency_overrides[get_payment_gateway] = lambda: sim_gw
    sim_app.dependency_overrides[get_checkout_service] = lambda: checkout_svc
    sim_app.dependency_overrides[get_orders_service] = lambda: orders_svc
    sim_app.dependency_overrides[get_payment_lifecycle_service] = lambda: pay_svc
    sim_app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    sim_token = create_access_token(
        subject=str(cust_user_id), role=UserRole.CUSTOMER, settings=sim_settings
    )
    sim_hdr = {"Authorization": f"Bearer {sim_token}"}

    # Cart initially holds prod_a + prod_b; checkout Collection -> simulate
    initial_on_hand_a = state.inventory[prod_a_id].on_hand_qty
    async with AsyncClient(
        transport=ASGITransport(app=sim_app), base_url="http://testserver"
    ) as client:
        cfg_sim = await client.get("/api/v1/checkout/config", headers=sim_hdr)
        assert cfg_sim.status_code == 200
        assert cfg_sim.json()["local_simulation_enabled"] is True
        assert cfg_sim.json()["payment_mode"] == "LOCAL_SIMULATED"

        conf = await client.post(
            "/api/v1/checkout/confirm",
            json={"fulfilment_type": "COLLECTION", "slot_id": str(coll_slot_id)},
            headers={**sim_hdr, "Idempotency-Key": "sim-flow-1"},
        )
        assert conf.status_code == 201
        conf_data = conf.json()
        assert conf_data["status"] == OrderStatus.PENDING_PAYMENT.value
        assert conf_data["payment_intent_id"].startswith("pi_sim_")
        assert state.inventory[prod_a_id].reserved_qty > Decimal("0.000")

        sim_ok = await client.post(
            f"/api/v1/orders/{conf_data['order_id']}/simulate-payment",
            json={"outcome": "succeeded"},
            headers=sim_hdr,
        )
        assert sim_ok.status_code == 200
        sim_body = sim_ok.json()
        assert sim_body["status"] == OrderStatus.CONFIRMED.value
        assert sim_body["payment"]["status"] == PaymentStatus.SUCCEEDED.value
        assert sim_body["payment"]["stripe_payment_intent_id"].startswith("pi_sim_")
        assert state.inventory[prod_a_id].reserved_qty == Decimal("0.000")
        assert state.inventory[prod_a_id].on_hand_qty < initial_on_hand_a
        assert any(
            log.action == "LOCAL_SIMULATED_PAYMENT_EXECUTED"
            and log.after_state is not None
            and log.after_state.get("payment_mode") == "LOCAL_SIMULATED"
            for log in state.audit_logs
        )
        assert any(
            "LOCAL_SIMULATED" in (hist.reason or "")
            for hist in state.status_history
            if hist.order_id == UUID(conf_data["order_id"])
        )

        # Simulated canceled failure releases slot & stock holds via release_pending_order_holds
        from app.modules.cart.models import CartItemModel
        from app.modules.customers.models import SubstitutionPreference

        cart_id = next(iter(state.carts.values())).id
        state.cart_items[(cart_id, prod_a_id)] = CartItemModel(
            id=uuid4(),
            cart_id=cart_id,
            product_id=prod_a_id,
            quantity=Decimal("2.000"),
            substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
            unit_price_snapshot_eur=state.products[prod_a_id].unit_price_incl_vat,
            deposit_snapshot_eur=state.products[prod_a_id].deposit_amount_eur,
            tax_rate_snapshot=Decimal("0.2300"),
        )
        reserved_slots_before = state.slots[deliv_slot_id].reserved_count
        addr_id = next(iter(state.addresses.keys()))
        conf2 = await client.post(
            "/api/v1/checkout/confirm",
            json={
                "fulfilment_type": "DELIVERY",
                "slot_id": str(deliv_slot_id),
                "address_id": str(addr_id),
            },
            headers={**sim_hdr, "Idempotency-Key": "sim-flow-2"},
        )
        assert conf2.status_code == 201
        conf2_id = conf2.json()["order_id"]
        assert state.slots[deliv_slot_id].reserved_count == reserved_slots_before + 1

        sim_cancel = await client.post(
            f"/api/v1/orders/{conf2_id}/simulate-payment",
            json={"outcome": "canceled"},
            headers=sim_hdr,
        )
        assert sim_cancel.status_code == 200
        assert sim_cancel.json()["status"] == OrderStatus.CANCELLED.value
        assert sim_cancel.json()["payment"]["status"] == PaymentStatus.CANCELLED.value
        assert state.slots[deliv_slot_id].reserved_count == reserved_slots_before
        assert state.inventory[prod_a_id].reserved_qty == Decimal("0.000")

        # Duplicate identical outcome is idempotent; conflicting transition returns 409
        dup_ok = await client.post(
            f"/api/v1/orders/{conf_data['order_id']}/simulate-payment",
            json={"outcome": "succeeded"},
            headers=sim_hdr,
        )
        assert dup_ok.status_code == 200
        assert dup_ok.json()["status"] == OrderStatus.CONFIRMED.value
        assert (
            sum(
                1
                for log in state.audit_logs
                if log.action == "LOCAL_SIMULATED_PAYMENT_EXECUTED"
                and log.entity_id == UUID(conf_data["order_id"])
            )
            == 1
        )

        conflict_after_ok = await client.post(
            f"/api/v1/orders/{conf_data['order_id']}/simulate-payment",
            json={"outcome": "canceled"},
            headers=sim_hdr,
        )
        assert conflict_after_ok.status_code == 409

        conflict_after_cancel = await client.post(
            f"/api/v1/orders/{conf2_id}/simulate-payment",
            json={"outcome": "succeeded"},
            headers=sim_hdr,
        )
        assert conflict_after_cancel.status_code == 409


@pytest.mark.api
async def test_payment_session_endpoint_authorization_and_secret_isolation() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    cust_user_id, _addr, _deliv, coll_slot_id, _prod_a, _prod_b = _seed_checkout_world(state)
    other_user_id = uuid4()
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
        other_user_id: UserModel(
            id=other_user_id,
            email="other@example.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    }

    app, settings, gw = _build_orders_app(state, users)
    from app.modules.checkout.dependencies import get_checkout_service
    from app.modules.checkout.schemas import CheckoutConfirmRequest
    from app.modules.checkout.service import CheckoutService
    from app.modules.slots.models import FulfilmentType

    checkout_svc = CheckoutService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_checkout_service] = lambda: checkout_svc

    confirm = await checkout_svc.confirm_checkout(
        cust_user_id,
        CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=coll_slot_id),
        idempotency_key="api-pay-session-1",
    )

    cust_tok = create_access_token(
        subject=str(cust_user_id),
        role=UserRole.CUSTOMER,
        settings=settings,
    )
    other_tok = create_access_token(
        subject=str(other_user_id),
        role=UserRole.CUSTOMER,
        settings=settings,
    )
    cust_hdr = {"Authorization": f"Bearer {cust_tok}"}
    other_hdr = {"Authorization": f"Bearer {other_tok}"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        unauth = await client.get(f"/api/v1/orders/{confirm.order_id}/payment-session")
        assert unauth.status_code == 401

        other_resp = await client.get(
            f"/api/v1/orders/{confirm.order_id}/payment-session",
            headers=other_hdr,
        )
        assert other_resp.status_code == 404

        detail = await client.get(f"/api/v1/orders/{confirm.order_id}", headers=cust_hdr)
        assert detail.status_code == 200
        assert "client_secret" not in detail.text

        session_resp = await client.get(
            f"/api/v1/orders/{confirm.order_id}/payment-session",
            headers=cust_hdr,
        )
        assert session_resp.status_code == 200
        body = session_resp.json()
        assert body["client_secret"] == confirm.client_secret
        assert body["payment_intent_id"] == confirm.payment_intent_id
        assert body["stripe_status"] == "requires_payment_method"

        # Mark PaymentIntent canceled on Stripe -> payment-session rejects as unusable
        expected_cents = to_stripe_cents(confirm.total_amount)
        gw.intents[confirm.payment_intent_id] = StripePaymentIntentSnapshot(
            payment_intent_id=confirm.payment_intent_id,
            status="canceled",
            amount_cents=expected_cents,
            currency="EUR",
            client_secret=confirm.client_secret,
            order_id_metadata=str(confirm.order_id),
        )
        unusable = await client.get(
            f"/api/v1/orders/{confirm.order_id}/payment-session",
            headers=cust_hdr,
        )
        assert unusable.status_code == 409
        assert unusable.json()["error"]["code"] == "PAYMENT_SESSION_UNUSABLE"
        assert confirm.client_secret not in unusable.text


@pytest.mark.api
async def test_simulate_payment_rejects_expired_reservation_and_releases_holds() -> None:
    from app.modules.checkout.dependencies import get_checkout_service, get_payment_gateway
    from app.modules.checkout.gateway import LocalSimulatedPaymentGateway
    from app.modules.checkout.service import CheckoutService

    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    cust_user_id, _addr, _deliv, coll_slot_id, prod_a_id, _prod_b = _seed_checkout_world(state)
    users = {
        cust_user_id: UserModel(
            id=cust_user_id,
            email="shopper@example.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
        )
    }
    sim_settings = Settings(
        app_env="local",
        enable_local_payment_simulation=True,
        stripe_secret_key="",
        stripe_webhook_secret="",
    )
    sim_app = create_app(sim_settings)
    sim_gw = LocalSimulatedPaymentGateway(
        app_env="local",
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    sim_app.dependency_overrides[get_payment_gateway] = lambda: sim_gw
    sim_app.dependency_overrides[get_checkout_service] = lambda: CheckoutService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=sim_gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    sim_app.dependency_overrides[get_orders_service] = lambda: OrdersService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        payment_gateway=sim_gw,
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    sim_app.dependency_overrides[get_payment_lifecycle_service] = lambda: PaymentLifecycleService(
        uow_factory=lambda: _OrdersSnapshotUoW(state),
        gateway=sim_gw,
        webhook_secret="",
        repo_factory=lambda _s: _MemoryOrdersRepo(state),
        now_fn=lambda: state.now,
    )
    sim_app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    sim_token = create_access_token(
        subject=str(cust_user_id), role=UserRole.CUSTOMER, settings=sim_settings
    )
    sim_hdr = {"Authorization": f"Bearer {sim_token}"}

    async with AsyncClient(transport=ASGITransport(app=sim_app), base_url="http://test") as client:
        conf = await client.post(
            "/api/v1/checkout/confirm",
            json={"fulfilment_type": "COLLECTION", "slot_id": str(coll_slot_id)},
            headers={**sim_hdr, "Idempotency-Key": "sim-expired-1"},
        )
        assert conf.status_code == 201
        conf_data = conf.json()
        order_id = UUID(conf_data["order_id"])
        pi_id = conf_data["payment_intent_id"]
        assert state.inventory[prod_a_id].reserved_qty > Decimal("0.000")

        # Advance clock past the 15-minute stock reservation TTL before worker sweeps
        state.now = now + timedelta(minutes=20)
        resp = await client.post(
            f"/api/v1/orders/{order_id}/simulate-payment",
            json={"outcome": "succeeded"},
            headers=sim_hdr,
        )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "RESERVATION_EXPIRED"
    assert state.simulated_payment_intents[pi_id].status == "canceled"
    assert state.orders[order_id].status == OrderStatus.CANCELLED.value
    assert state.slots[coll_slot_id].reserved_count == 0
    assert state.inventory[prod_a_id].reserved_qty == Decimal("0.000")


@pytest.mark.api
async def test_picker_staff_cannot_cancel_order_via_admin_status_patch() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _OrdersMemoryState(now)
    cust_user_id, _addr, deliv_slot_id, _coll, prod_a_id, prod_b_id = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a_id,
        product_b_id=prod_b_id,
    )
    picker_id = uuid4()
    manager_id = uuid4()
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
    }

    app, settings, _gw = _build_orders_app(state, users)
    picker_token = create_access_token(
        subject=str(picker_id), role=UserRole.PICKER_STAFF, settings=settings
    )
    manager_token = create_access_token(
        subject=str(manager_id), role=UserRole.STORE_MANAGER, settings=settings
    )
    picker_hdr = {"Authorization": f"Bearer {picker_token}"}
    manager_hdr = {"Authorization": f"Bearer {manager_token}"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"to_status": "CANCELLED", "reason": "Unauthorized picker cancel"},
            headers=picker_hdr,
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "INSUFFICIENT_PERMISSIONS"
        assert state.orders[order_id].status == OrderStatus.CONFIRMED.value

        cust_cancel_denied = await client.post(
            f"/api/v1/orders/{order_id}/cancel",
            json={"reason": "Unauthorized picker cancel via customer route"},
            headers=picker_hdr,
        )
        assert cust_cancel_denied.status_code == 404
        assert state.orders[order_id].status == OrderStatus.CONFIRMED.value

        allowed = await client.patch(
            f"/api/v1/admin/orders/{order_id}/status",
            json={"to_status": "CANCELLED", "reason": "Manager store cancel"},
            headers=manager_hdr,
        )
        assert allowed.status_code == 200
        assert allowed.json()["status"] == OrderStatus.CANCELLED.value
