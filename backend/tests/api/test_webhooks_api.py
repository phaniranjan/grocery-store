import hashlib
import hmac
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from app.config import Settings
from app.core.exceptions import ExternalServiceUnavailableError
from app.core.money import to_stripe_cents
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.checkout.dependencies import get_checkout_service
from app.modules.checkout.service import CheckoutService
from app.modules.orders.models import OrderStatus
from app.modules.payments.dependencies import get_payment_lifecycle_service
from app.modules.payments.models import WebhookEventStatus
from app.modules.payments.service import PaymentLifecycleService
from app.modules.slots.models import FulfilmentType
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService
from tests.unit.test_checkout_service import (
    _MemoryCheckoutRepo,
    _MemoryState,
    _seed_checkout_world,
    _SnapshotUoW,
)
from tests.unit.test_payments_service import _MockStripeGateway

_SECRET = "whsec_api_contract_secret_xyz"


def _sign(raw_body: bytes, ts: int, secret: str = _SECRET) -> str:
    digest = hmac.new(
        secret.encode("utf-8"), f"{ts}.".encode() + raw_body, hashlib.sha256
    ).hexdigest()
    return f"t={ts},v1={digest}"


def _build_app(
    state: _MemoryState,
    users: dict[UUID, UserModel],
    *,
    fail_on_audit_once: bool = False,
) -> tuple[FastAPI, Settings, _MockStripeGateway]:
    settings = Settings(app_env="test", stripe_webhook_secret=_SECRET)
    app = create_app(settings)
    stripe_gw = _MockStripeGateway()

    checkout_svc = CheckoutService(
        uow_factory=lambda: _SnapshotUoW(state),
        payment_gateway=stripe_gw,
        repo_factory=lambda _s: _MemoryCheckoutRepo(state),
        now_fn=lambda: state.now,
    )

    state_flags = {"fail_once": fail_on_audit_once}

    class _FaultInjectedRepo(_MemoryCheckoutRepo):
        async def add_audit_log(self, entry: Any) -> Any:
            if state_flags["fail_once"]:
                state_flags["fail_once"] = False
                raise ExternalServiceUnavailableError("Simulated transient DB write failure")
            return await super().add_audit_log(entry)

    payment_svc = PaymentLifecycleService(
        uow_factory=lambda: _SnapshotUoW(state),
        gateway=stripe_gw,
        webhook_secret=_SECRET,
        repo_factory=lambda _s: _FaultInjectedRepo(state),
        now_fn=lambda: state.now,
    )

    app.dependency_overrides[get_checkout_service] = lambda: checkout_svc
    app.dependency_overrides[get_payment_lifecycle_service] = lambda: payment_svc
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings, stripe_gw


@pytest.mark.api
async def test_stripe_webhook_http_signature_idempotency_and_rollback_safety() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    state = _MemoryState(now)
    user_id, address_id, deliv_slot_id, _coll, _id_a, _id_b = _seed_checkout_world(state)
    user = UserModel(
        id=user_id,
        email="webhook-customer@example.ie",
        password_hash="hashed",
        role="CUSTOMER",
        is_active=True,
        created_at=now,
    )
    users = {user_id: user}

    app, settings, _gw = _build_app(state, users, fail_on_audit_once=True)
    # Use _ToggleGateway token helper style via create_access_token
    from app.core.security import UserRole, create_access_token

    token = create_access_token(subject=str(user_id), role=UserRole.CUSTOMER, settings=settings)
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "api-wh-1"}

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        confirm_resp = await client.post(
            "/api/v1/checkout/confirm",
            json={
                "fulfilment_type": FulfilmentType.DELIVERY.value,
                "slot_id": str(deliv_slot_id),
                "address_id": str(address_id),
            },
            headers=headers,
        )
        assert confirm_resp.status_code == 201
        confirm_data = confirm_resp.json()

        raw_evt = json.dumps(
            {
                "id": "evt_api_1",
                "type": "payment_intent.succeeded",
                "data": {
                    "object": {
                        "id": confirm_data["payment_intent_id"],
                        "amount": to_stripe_cents(Decimal(confirm_data["total_amount"])),
                        "amount_received": to_stripe_cents(Decimal(confirm_data["total_amount"])),
                        "currency": "eur",
                        "metadata": {"order_id": confirm_data["order_id"]},
                    }
                },
            }
        ).encode("utf-8")

        # 1. Bad signature -> 401 INVALID_STRIPE_SIGNATURE
        bad_sig = await client.post(
            "/api/v1/webhooks/stripe",
            content=raw_evt,
            headers={"Stripe-Signature": f"t={int(now.timestamp())},v1=deadbeef"},
        )
        assert bad_sig.status_code == 401
        assert bad_sig.json()["error"]["code"] == "INVALID_STRIPE_SIGNATURE"

        valid_sig = _sign(raw_evt, int(now.timestamp()))

        # 2. Mid-flight DB error rolls back cleanly: order stays PENDING_PAYMENT,
        # webhook not PROCESSED
        mid_fail = await client.post(
            "/api/v1/webhooks/stripe",
            content=raw_evt,
            headers={"Stripe-Signature": valid_sig},
        )
        assert mid_fail.status_code == 503
        assert (
            state.orders[UUID(confirm_data["order_id"])].status == OrderStatus.PENDING_PAYMENT.value
        )
        assert "evt_api_1" not in state.webhook_events

        # 3. Stripe retry succeeds cleanly & marks webhook_events PROCESSED
        ok_resp = await client.post(
            "/api/v1/webhooks/stripe",
            content=raw_evt,
            headers={"Stripe-Signature": valid_sig},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["outcome"] == "order_confirmed"
        assert state.orders[UUID(confirm_data["order_id"])].status == OrderStatus.CONFIRMED.value
        assert state.webhook_events["evt_api_1"].status == WebhookEventStatus.PROCESSED.value
        assert state.webhook_events["evt_api_1"].processed_at is not None

        # 4. Duplicate retry -> 200 duplicate_ignored
        dup_resp = await client.post(
            "/api/v1/webhooks/stripe",
            content=raw_evt,
            headers={"Stripe-Signature": valid_sig},
        )
        assert dup_resp.status_code == 200
        assert dup_resp.json()["outcome"] == "duplicate_ignored"
        assert len(state.outbox_jobs) == 1
