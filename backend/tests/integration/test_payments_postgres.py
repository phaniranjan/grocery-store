import asyncio
import hashlib
import hmac
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import ExternalServiceUnavailableError, PaymentRejectedError
from app.core.money import to_stripe_cents
from app.core.security import PasswordHasher, UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.main import create_app
from app.modules.checkout.dependencies import get_payment_gateway
from app.modules.checkout.gateway import (
    PaymentInitiationResult,
    StripePaymentIntentSnapshot,
    StripeRefundResult,
    StripeRefundSnapshot,
)
from app.modules.checkout.schemas import CheckoutConfirmRequest
from app.modules.checkout.service import CheckoutService
from app.modules.payments.models import PaymentStatus
from app.modules.payments.service import PaymentLifecycleService
from app.modules.slots.models import FulfilmentType
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[2]
_WEBHOOK_SECRET = "whsec_pg_integration_secret_1234"


def _run_alembic(*args: str) -> None:
    alembic_exe = Path(sys.executable).with_name("alembic")
    cmd = (
        [str(alembic_exe), *args]
        if alembic_exe.exists()
        else [sys.executable, "-m", "alembic", *args]
    )
    subprocess.run(cmd, cwd=BACKEND_ROOT, check=True, capture_output=True, text=True)


def _sign_stripe_event(raw_body: bytes, *, ts: int) -> str:
    sig = hmac.new(
        _WEBHOOK_SECRET.encode("utf-8"),
        f"{ts}.".encode() + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return f"t={ts},v1={sig}"


@pytest.fixture
async def migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for payment integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(stripe_webhook_secret=_WEBHOOK_SECRET)
    finally:
        _run_alembic("downgrade", "base")


class _PostgresStripeGateway:
    def __init__(self) -> None:
        self.intents: dict[str, StripePaymentIntentSnapshot] = {}
        self.refunds: dict[str, StripeRefundSnapshot] = {}
        self.refunds_by_idempotency_key: dict[str, StripeRefundSnapshot] = {}
        self.initiate_mode: str = "requires_payment_method"
        self.cancel_mode: str = "canceled"
        self.next_refund_status: str = "succeeded"
        self.next_refund_amount_delta_cents: int = 0
        self.refund_uncertain: bool = False
        self.record_refund_before_uncertain: bool = False
        self.refund_calls = 0
        self.retrieve_refund_calls = 0
        self.find_refund_by_idempotency_calls = 0

    async def initiate_payment(
        self,
        *,
        order_id: UUID,
        order_number: str,
        amount_eur: Decimal,
        amount_cents: int,
        currency: str,
        idempotency_key: str,
    ) -> PaymentInitiationResult:
        _ = (order_number, amount_eur, currency, idempotency_key)
        pi_id = f"pi_pg_{order_id}"
        if self.initiate_mode == "rejected":
            raise PaymentRejectedError("Card declined", details=[{"order_id": str(order_id)}])
        if self.initiate_mode == "uncertain":
            raise ExternalServiceUnavailableError(
                "Payment gateway status uncertain.", code="PAYMENT_STATUS_UNCERTAIN"
            )
        self.intents[pi_id] = StripePaymentIntentSnapshot(
            payment_intent_id=pi_id,
            status=self.initiate_mode,
            amount_cents=amount_cents,
            currency="EUR",
            client_secret=f"{pi_id}_secret",
            order_id_metadata=str(order_id),
        )
        pmt_status = (
            PaymentStatus.SUCCEEDED
            if self.initiate_mode == "succeeded"
            else PaymentStatus.AUTHORIZED
            if self.initiate_mode == "processing"
            else PaymentStatus.REQUIRES_PAYMENT
        )
        return PaymentInitiationResult(
            payment_intent_id=pi_id,
            client_secret=f"{pi_id}_secret",
            payment_status=pmt_status,
        )

    async def retrieve_payment_intent(
        self, *, payment_intent_id: str
    ) -> StripePaymentIntentSnapshot | None:
        return self.intents.get(payment_intent_id)

    async def cancel_payment_intent(
        self, *, payment_intent_id: str, idempotency_key: str
    ) -> StripePaymentIntentSnapshot:
        _ = idempotency_key
        existing = self.intents[payment_intent_id]
        updated = StripePaymentIntentSnapshot(
            payment_intent_id=payment_intent_id,
            status=self.cancel_mode,
            amount_cents=existing.amount_cents,
            currency=existing.currency,
            client_secret=existing.client_secret,
            order_id_metadata=existing.order_id_metadata,
        )
        self.intents[payment_intent_id] = updated
        return updated

    async def create_refund(
        self,
        *,
        payment_intent_id: str,
        amount_cents: int,
        reason: str,
        idempotency_key: str,
    ) -> StripeRefundResult:
        _ = reason
        self.refund_calls += 1
        refund_id = f"re_pg_{idempotency_key}"
        returned_cents = amount_cents + self.next_refund_amount_delta_cents
        if self.refund_uncertain:
            if self.record_refund_before_uncertain:
                snap = StripeRefundSnapshot(
                    stripe_refund_id=refund_id,
                    payment_intent_id=payment_intent_id,
                    status=self.next_refund_status,
                    amount_cents=returned_cents,
                    currency="EUR",
                    idempotency_key_metadata=idempotency_key,
                )
                self.refunds[refund_id] = snap
                self.refunds_by_idempotency_key[idempotency_key] = snap
            raise ExternalServiceUnavailableError(
                "Stripe refund network timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        snap = StripeRefundSnapshot(
            stripe_refund_id=refund_id,
            payment_intent_id=payment_intent_id,
            status=self.next_refund_status,
            amount_cents=returned_cents,
            currency="EUR",
            idempotency_key_metadata=idempotency_key,
        )
        self.refunds[refund_id] = snap
        self.refunds_by_idempotency_key[idempotency_key] = snap
        return StripeRefundResult(
            stripe_refund_id=refund_id,
            status=self.next_refund_status,
            amount_cents=returned_cents,
        )

    async def retrieve_refund(
        self,
        *,
        refund_id: str,
    ) -> StripeRefundSnapshot | None:
        self.retrieve_refund_calls += 1
        return self.refunds.get(refund_id)

    async def find_refund_by_idempotency_key(
        self,
        *,
        payment_intent_id: str,
        idempotency_key: str,
    ) -> StripeRefundSnapshot | None:
        self.find_refund_by_idempotency_calls += 1
        snap = self.refunds_by_idempotency_key.get(idempotency_key)
        if snap is not None and snap.payment_intent_id in (None, payment_intent_id):
            return snap
        return None


@pytest.mark.integration
async def test_payments_compensation_webhook_recovery_and_expiry_race_in_postgres(
    migrated_db: Settings,
) -> None:
    app = create_app(migrated_db)
    gateway = _PostgresStripeGateway()
    app.dependency_overrides[get_payment_gateway] = lambda: gateway
    now = datetime.now(UTC)

    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        engine = app.state.db_engine
        session_factory = app.state.session_factory
        manager_id = uuid4()
        std_tax_id = uuid4()
        pw_hash = PasswordHasher().hash_password("ManagerPay123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'mgr-pay@grocerystore.ie', :pw, :role, TRUE)"
                ),
                {"id": manager_id, "pw": pw_hash, "role": UserRole.STORE_MANAGER.value},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) VALUES "
                    "(:s_id, 'STANDARD_23', 'Standard 23%', 0.2300, TRUE)"
                ),
                {"s_id": std_tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, min_order_eur, delivery_fee_eur, collection_fee_eur, "
                    "delivery_vat_mode, vat_rounding_mode, tax_config_confirmed, "
                    "allowed_eircode_prefixes) "
                    "VALUES (1, 'Dublin Grocer', 5.00, 3.00, 0.00, 'STANDARD_23', 'LINE_LEVEL', "
                    "TRUE, ARRAY['D02']) "
                    "ON CONFLICT (id) DO UPDATE SET "
                    "min_order_eur = 5.00, delivery_fee_eur = 3.00, collection_fee_eur = 0.00, "
                    "delivery_vat_mode = 'STANDARD_23', vat_rounding_mode = 'LINE_LEVEL', "
                    "tax_config_confirmed = TRUE, allowed_eircode_prefixes = ARRAY['D02']"
                )
            )

        mgr_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "mgr-pay@grocerystore.ie", "password": "ManagerPay123!"},
        )
        assert mgr_login.status_code == 200
        mgr_hdr = {"Authorization": f"Bearer {mgr_login.json()['access_token']}"}

        cat_id = (
            await client.post(
                "/api/v1/admin/categories", json={"name": "Pay Goods"}, headers=mgr_hdr
            )
        ).json()["id"]
        prod_id = UUID(
            (
                await client.post(
                    "/api/v1/admin/products",
                    json={
                        "category_id": cat_id,
                        "tax_category_id": str(std_tax_id),
                        "sku": "PAY-1",
                        "name": "Artisan Cheese",
                        "pricing_unit": "UNIT",
                        "unit_display_label": "200g",
                        "unit_price_incl_vat": "10.00",
                        "deposit_amount_eur": "0.00",
                        "initial_stock_qty": "2",
                    },
                    headers=mgr_hdr,
                )
            ).json()["id"]
        )
        promo_resp = await client.post(
            "/api/v1/admin/promotions",
            json={
                "code": "LAST1",
                "discount_type": "FIXED_AMOUNT",
                "discount_value": "2.00",
                "min_order_eur": "5.00",
                "max_uses": 1,
                "max_uses_per_customer": 1,
                "starts_at": (now - timedelta(hours=1)).isoformat(),
                "ends_at": (now + timedelta(days=5)).isoformat(),
                "is_active": True,
            },
            headers=mgr_hdr,
        )
        assert promo_resp.status_code == 201
        promo_id = UUID(promo_resp.json()["id"])

        slot_resp = await client.post(
            "/api/v1/admin/slots",
            json={
                "slot_type": "COLLECTION",
                "slot_date": (now + timedelta(days=2)).date().isoformat(),
                "starts_at": (now + timedelta(days=2)).isoformat(),
                "ends_at": (now + timedelta(days=2, hours=2)).isoformat(),
                "cutoff_at": (now + timedelta(days=2) - timedelta(hours=2)).isoformat(),
                "max_orders": 1,
            },
            headers=mgr_hdr,
        )
        assert slot_resp.status_code == 201
        slot_id = UUID(slot_resp.json()["id"])

        async def _register_buyer(email: str) -> tuple[UUID, dict[str, str]]:
            reg = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": email,
                    "password": "BuyerPassword123!",
                    "first_name": "Pay",
                    "last_name": "Buyer",
                    "phone": "+353871234999",
                },
            )
            assert reg.status_code == 201
            hdr = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            me = await client.get("/api/v1/customers/me", headers=hdr)
            return UUID(me.json()["user_id"]), hdr

        buyer1_id, buyer1_hdr = await _register_buyer("pay-buyer-1@example.ie")
        _buyer2_id, buyer2_hdr = await _register_buyer("pay-buyer-2@example.ie")
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(prod_id), "quantity": "1"},
                headers=buyer1_hdr,
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/cart/promo",
                json={"code": "LAST1"},
                headers=buyer1_hdr,
            )
        ).status_code == 200

        # 1. Definitive Phase B rejection -> Tx_Compensate frees stock, slot, and LAST1 promo!
        gateway.initiate_mode = "rejected"
        rej_resp = await client.post(
            "/api/v1/checkout/confirm",
            json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
            headers={**buyer1_hdr, "Idempotency-Key": "pg-reject-1"},
        )
        assert rej_resp.status_code == 422
        assert rej_resp.json()["error"]["code"] == "PAYMENT_REJECTED"

        # Replay returns cached 422
        rej_replay = await client.post(
            "/api/v1/checkout/confirm",
            json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
            headers={**buyer1_hdr, "Idempotency-Key": "pg-reject-1"},
        )
        assert rej_replay.status_code == 422

        async with engine.connect() as conn:
            promo_uses = await conn.scalar(
                text("SELECT current_uses FROM promotions WHERE id = :id"), {"id": promo_id}
            )
            redemption_cnt = await conn.scalar(text("SELECT count(*) FROM promotion_redemptions"))
            reserved_slot = await conn.scalar(
                text("SELECT reserved_count FROM fulfilment_slots WHERE id = :id"), {"id": slot_id}
            )
            reserved_stock = await conn.scalar(
                text("SELECT reserved_qty FROM inventory_items WHERE product_id = :id"),
                {"id": prod_id},
            )
            assert promo_uses == 0
            assert redemption_cnt == 0
            assert reserved_slot == 0
            assert reserved_stock == Decimal("0.000")

        # 2. Buyer 2 claims slot & LAST1 promo, expires -> concurrent recovery + buyer 1 race
        gateway.initiate_mode = "requires_payment_method"
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(prod_id), "quantity": "1"},
                headers=buyer2_hdr,
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/cart/promo",
                json={"code": "LAST1"},
                headers=buyer2_hdr,
            )
        ).status_code == 200

        b2_confirm = await client.post(
            "/api/v1/checkout/confirm",
            json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
            headers={**buyer2_hdr, "Idempotency-Key": "pg-b2-exp"},
        )
        assert b2_confirm.status_code == 201
        b2_data = b2_confirm.json()
        b2_order_id = UUID(b2_data["order_id"])
        b2_pi = b2_data["payment_intent_id"]

        # Backdate reservation expires_at in DB so order is expired
        past = datetime.now(UTC) - timedelta(minutes=20)
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE orders SET created_at = :past WHERE id = :oid"),
                {"past": past, "oid": b2_order_id},
            )
            await conn.execute(
                text("UPDATE stock_reservations SET expires_at = :past WHERE order_id = :oid"),
                {"past": past, "oid": b2_order_id},
            )

        # Buyer 1 adds 1 unit to cart; race RECOVER_STALE_PAYMENTS vs buyer 1 checkout
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(prod_id), "quantity": "1"},
                headers=buyer1_hdr,
            )
        ).status_code == 200
        payment_svc = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            gateway=gateway,
            webhook_secret=_WEBHOOK_SECRET,
        )
        checkout_svc = CheckoutService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gateway,
        )

        # Run two stale recovery sweeps + buyer1 checkout concurrently
        race_results = await asyncio.gather(
            payment_svc.recover_stale_payments(),
            payment_svc.recover_stale_payments(),
            checkout_svc.confirm_checkout(
                buyer1_id,
                CheckoutConfirmRequest(fulfilment_type=FulfilmentType.COLLECTION, slot_id=slot_id),
                idempotency_key="pg-b1-after-exp",
            ),
            return_exceptions=True,
        )
        # No deadlocks or unexpected exceptions
        for item in race_results[:2]:
            assert not isinstance(item, BaseException), f"Recovery error: {item!r}"
        assert sum(getattr(item, "expired_released", 0) for item in race_results[:2]) == 1

        # Verify buyer 2 order cancelled cleanly & invariants hold
        async with engine.connect() as conn:
            b2_status = await conn.scalar(
                text("SELECT status FROM orders WHERE id = :id"), {"id": b2_order_id}
            )
            b2_res_status = await conn.scalar(
                text("SELECT status FROM stock_reservations WHERE order_id = :id"),
                {"id": b2_order_id},
            )
            inv_row = (
                await conn.execute(
                    text(
                        "SELECT on_hand_qty, reserved_qty FROM inventory_items "
                        "WHERE product_id = :id"
                    ),
                    {"id": prod_id},
                )
            ).one()
            assert b2_status == "CANCELLED"
            assert b2_res_status == "EXPIRED"
            assert Decimal("0.000") <= inv_row[1] <= inv_row[0]

        # 3. Late payment_intent.succeeded webhooks arrive -> single EXPIRY_RACE_AUTO_REFUND
        late_payload: dict[str, Any] = {
            "id": "evt_pg_late_1",
            "type": "payment_intent.succeeded",
            "data": {
                "object": {
                    "id": b2_pi,
                    "amount": to_stripe_cents(Decimal(b2_data["total_amount"])),
                    "amount_received": to_stripe_cents(Decimal(b2_data["total_amount"])),
                    "currency": "eur",
                    "metadata": {"order_id": str(b2_order_id)},
                }
            },
        }
        raw1 = json.dumps(late_payload).encode("utf-8")
        raw2 = json.dumps({**late_payload, "id": "evt_pg_late_2"}).encode("utf-8")
        ts_now = int(datetime.now(UTC).timestamp())

        wh_res1 = await client.post(
            "/api/v1/webhooks/stripe",
            content=raw1,
            headers={"Stripe-Signature": _sign_stripe_event(raw1, ts=ts_now)},
        )
        wh_res2 = await client.post(
            "/api/v1/webhooks/stripe",
            content=raw2,
            headers={"Stripe-Signature": _sign_stripe_event(raw2, ts=ts_now)},
        )
        assert wh_res1.status_code == 200
        assert wh_res1.json()["outcome"] == "expiry_race_auto_refunded"
        assert wh_res2.status_code == 200
        assert wh_res2.json()["outcome"] == "already_auto_refunded"
        assert gateway.refund_calls == 1

        async with engine.connect() as conn:
            refund_cnt = await conn.scalar(
                text(
                    "SELECT count(*) FROM refunds "
                    "WHERE order_id = :id AND reason = 'EXPIRY_RACE_AUTO_REFUND'"
                ),
                {"id": b2_order_id},
            )
            b2_pmt_status = await conn.scalar(
                text("SELECT status FROM payments WHERE order_id = :id"), {"id": b2_order_id}
            )
            audit_cnt = await conn.scalar(
                text(
                    "SELECT count(*) FROM audit_logs "
                    "WHERE entity_id = :id AND action = 'EXPIRY_RACE_AUTO_REFUND'"
                ),
                {"id": b2_order_id},
            )
            outbox_cnt = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"expiry_auto_refund:{b2_order_id}"},
            )
            wh_processed = await conn.scalar(
                text(
                    "SELECT count(*) FROM webhook_events "
                    "WHERE status = 'PROCESSED' AND processed_at IS NOT NULL"
                )
            )
            assert refund_cnt == 1
            assert b2_pmt_status == "REFUNDED"
            assert audit_cnt == 1
            assert outbox_cnt == 1
            assert wh_processed == 2

        # 4. Concurrent duplicate webhook delivery on a fresh order
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(prod_id), "quantity": "1"},
                headers=buyer2_hdr,
            )
        ).status_code == 200
        gateway.initiate_mode = "requires_payment_method"
        # Ensure slot max_orders allows another booking
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE fulfilment_slots SET max_orders = 3 WHERE id = :id"), {"id": slot_id}
            )
        b2_second = await client.post(
            "/api/v1/checkout/confirm",
            json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
            headers={**buyer2_hdr, "Idempotency-Key": "pg-b2-ok"},
        )
        assert b2_second.status_code == 201
        b2_second_data = b2_second.json()
        succ_raw = json.dumps(
            {
                "id": "evt_pg_ok_1",
                "type": "payment_intent.succeeded",
                "data": {
                    "object": {
                        "id": b2_second_data["payment_intent_id"],
                        "amount": to_stripe_cents(Decimal(b2_second_data["total_amount"])),
                        "amount_received": to_stripe_cents(Decimal(b2_second_data["total_amount"])),
                        "currency": "eur",
                        "metadata": {"order_id": b2_second_data["order_id"]},
                    }
                },
            }
        ).encode("utf-8")
        ok_sig = _sign_stripe_event(succ_raw, ts=int(datetime.now(UTC).timestamp()))
        # Deliver twice concurrently -> exactly one ORDER_COMMIT movement & one outbox job
        ok_wh_1, ok_wh_2 = await asyncio.gather(
            client.post(
                "/api/v1/webhooks/stripe", content=succ_raw, headers={"Stripe-Signature": ok_sig}
            ),
            client.post(
                "/api/v1/webhooks/stripe", content=succ_raw, headers={"Stripe-Signature": ok_sig}
            ),
        )
        assert ok_wh_1.status_code == 200
        assert ok_wh_2.status_code == 200

        async with engine.connect() as conn:
            ord_status = await conn.scalar(
                text("SELECT status FROM orders WHERE id = :id"),
                {"id": UUID(b2_second_data["order_id"])},
            )
            mv_cnt = await conn.scalar(
                text(
                    "SELECT count(*) FROM inventory_movements "
                    "WHERE reference_id = :id AND reason = 'ORDER_COMMIT'"
                ),
                {"id": UUID(b2_second_data["order_id"])},
            )
            email_cnt = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"order_confirmed:{b2_second_data['order_id']}"},
            )
            assert ord_status == "CONFIRMED"
            assert mv_cnt == 1
            assert email_cnt == 1

        # 5. Mismatched webhook PI / amount rejected + stuck PENDING refund reconciled in Postgres
        bad_pi_raw = json.dumps(
            {
                "id": "evt_pg_bad_pi",
                "type": "payment_intent.succeeded",
                "data": {
                    "object": {
                        "id": "pi_pg_wrong_intent",
                        "amount": to_stripe_cents(Decimal(b2_second_data["total_amount"])),
                        "amount_received": to_stripe_cents(Decimal(b2_second_data["total_amount"])),
                        "currency": "eur",
                        "metadata": {"order_id": b2_second_data["order_id"]},
                    }
                },
            }
        ).encode("utf-8")
        bad_pi_resp = await client.post(
            "/api/v1/webhooks/stripe",
            content=bad_pi_raw,
            headers={
                "Stripe-Signature": _sign_stripe_event(
                    bad_pi_raw, ts=int(datetime.now(UTC).timestamp())
                )
            },
        )
        assert bad_pi_resp.status_code == 409
        assert bad_pi_resp.json()["error"]["code"] == "PAYMENT_INTENT_MISMATCH"

        stuck_refund_id = uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO refunds (id, payment_id, order_id, stripe_refund_id, amount, "
                    "reason, status, created_at) "
                    "VALUES (:rid, (SELECT id FROM payments WHERE order_id = :oid), :oid, "
                    "NULL, :amt, 'EXPIRY_RACE_AUTO_REFUND', 'PENDING', :ts)"
                ),
                {
                    "rid": stuck_refund_id,
                    "oid": UUID(b2_second_data["order_id"]),
                    "amt": Decimal(b2_second_data["total_amount"]),
                    "ts": datetime.now(UTC) - timedelta(minutes=5),
                },
            )
        rec_summary = await payment_svc.recover_stale_payments()
        assert rec_summary.reconciled_pending_refunds == 1
        async with engine.connect() as conn:
            rec_status = await conn.scalar(
                text("SELECT status FROM refunds WHERE id = :rid"), {"rid": stuck_refund_id}
            )
            assert rec_status == "SUCCEEDED"

        # 6. charge.refunded partial vs attributed reconciliation in Postgres
        b2_second_oid = UUID(b2_second_data["order_id"])
        wh_pending_ref_id = uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE payments SET status = 'SUCCEEDED', amount_refunded = 0.00 "
                    "WHERE order_id = :oid"
                ),
                {"oid": b2_second_oid},
            )
            await conn.execute(
                text(
                    "INSERT INTO refunds (id, payment_id, order_id, stripe_refund_id, amount, "
                    "reason, status, created_at) "
                    "VALUES (:rid, (SELECT id FROM payments WHERE order_id = :oid), :oid, "
                    "NULL, :amt, 'EXPIRY_RACE_AUTO_REFUND', 'PENDING', :ts)"
                ),
                {
                    "rid": wh_pending_ref_id,
                    "oid": b2_second_oid,
                    "amt": Decimal(b2_second_data["total_amount"]),
                    "ts": datetime.now(UTC),
                },
            )

        b2_cents = to_stripe_cents(Decimal(b2_second_data["total_amount"]))
        partial_chg_raw = json.dumps(
            {
                "id": "evt_pg_chg_partial",
                "type": "charge.refunded",
                "data": {
                    "object": {
                        "payment_intent": b2_second_data["payment_intent_id"],
                        "amount": b2_cents,
                        "amount_captured": b2_cents,
                        "amount_refunded": 200,
                        "currency": "eur",
                        "refunds": {
                            "data": [
                                {
                                    "id": "re_pg_manual_200",
                                    "amount": 200,
                                    "currency": "eur",
                                    "status": "succeeded",
                                    "payment_intent": b2_second_data["payment_intent_id"],
                                }
                            ]
                        },
                        "metadata": {"order_id": b2_second_data["order_id"]},
                    }
                },
            }
        ).encode("utf-8")
        partial_chg_resp = await client.post(
            "/api/v1/webhooks/stripe",
            content=partial_chg_raw,
            headers={
                "Stripe-Signature": _sign_stripe_event(
                    partial_chg_raw, ts=int(datetime.now(UTC).timestamp())
                )
            },
        )
        assert partial_chg_resp.status_code == 200

        async with engine.connect() as conn:
            pmt_partial_row = (
                await conn.execute(
                    text("SELECT status, amount_refunded FROM payments WHERE order_id = :oid"),
                    {"oid": b2_second_oid},
                )
            ).one()
            ref_still_pending = await conn.scalar(
                text("SELECT status FROM refunds WHERE id = :rid"), {"rid": wh_pending_ref_id}
            )
            assert pmt_partial_row[0] == "PARTIALLY_REFUNDED"
            assert pmt_partial_row[1] == Decimal("2.00")
            assert ref_still_pending == "PENDING"

        full_chg_raw = json.dumps(
            {
                "id": "evt_pg_chg_full",
                "type": "charge.refunded",
                "data": {
                    "object": {
                        "payment_intent": b2_second_data["payment_intent_id"],
                        "amount": b2_cents,
                        "amount_captured": b2_cents,
                        "amount_refunded": b2_cents,
                        "currency": "eur",
                        "refunds": {
                            "data": [
                                {
                                    "id": "re_pg_attr_full",
                                    "amount": b2_cents,
                                    "currency": "eur",
                                    "status": "succeeded",
                                    "payment_intent": b2_second_data["payment_intent_id"],
                                    "metadata": {
                                        "idempotency_key": f"refund_expiry_{b2_second_oid}",
                                        "system_reason": "EXPIRY_RACE_AUTO_REFUND",
                                    },
                                }
                            ]
                        },
                        "metadata": {"order_id": b2_second_data["order_id"]},
                    }
                },
            }
        ).encode("utf-8")
        full_chg_resp = await client.post(
            "/api/v1/webhooks/stripe",
            content=full_chg_raw,
            headers={
                "Stripe-Signature": _sign_stripe_event(
                    full_chg_raw, ts=int(datetime.now(UTC).timestamp())
                )
            },
        )
        assert full_chg_resp.status_code == 200

        async with engine.connect() as conn:
            pmt_full_row = (
                await conn.execute(
                    text("SELECT status, amount_refunded FROM payments WHERE order_id = :oid"),
                    {"oid": b2_second_oid},
                )
            ).one()
            ref_row = (
                await conn.execute(
                    text("SELECT status, stripe_refund_id FROM refunds WHERE id = :rid"),
                    {"rid": wh_pending_ref_id},
                )
            ).one()
            assert pmt_full_row[0] == "REFUNDED"
            assert pmt_full_row[1] == Decimal(b2_second_data["total_amount"])
            assert ref_row[0] == "SUCCEEDED"
            assert ref_row[1] == "re_pg_attr_full"

        # 7. Customer POST /orders/{id}/sync-payment + concurrent webhook convergence in Postgres
        sync_prod_id = UUID(
            (
                await client.post(
                    "/api/v1/admin/products",
                    json={
                        "category_id": cat_id,
                        "tax_category_id": str(std_tax_id),
                        "sku": "SYNC-1",
                        "name": "Irish Butter",
                        "pricing_unit": "UNIT",
                        "unit_display_label": "227g",
                        "unit_price_incl_vat": "6.00",
                        "deposit_amount_eur": "0.00",
                        "initial_stock_qty": "5",
                    },
                    headers=mgr_hdr,
                )
            ).json()["id"]
        )
        sync_slot_id = UUID(
            (
                await client.post(
                    "/api/v1/admin/slots",
                    json={
                        "slot_type": "COLLECTION",
                        "slot_date": (now + timedelta(days=3)).date().isoformat(),
                        "starts_at": (now + timedelta(days=3)).isoformat(),
                        "ends_at": (now + timedelta(days=3, hours=2)).isoformat(),
                        "cutoff_at": (now + timedelta(days=3) - timedelta(hours=2)).isoformat(),
                        "max_orders": 5,
                    },
                    headers=mgr_hdr,
                )
            ).json()["id"]
        )
        _, sync_hdr = await _register_buyer("sync.pg@grocerystore.ie")
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(sync_prod_id), "quantity": "2"},
                headers=sync_hdr,
            )
        ).status_code == 200
        sync_conf = await client.post(
            "/api/v1/checkout/confirm",
            json={"fulfilment_type": "COLLECTION", "slot_id": str(sync_slot_id)},
            headers={**sync_hdr, "Idempotency-Key": "pg-sync-confirm-1"},
        )
        assert sync_conf.status_code == 201
        sync_data = sync_conf.json()
        sync_oid = sync_data["order_id"]
        sync_pi = sync_data["payment_intent_id"]
        sync_cents = to_stripe_cents(Decimal(sync_data["total_amount"]))

        # Processing state keeps order PENDING_PAYMENT
        gateway.intents[sync_pi] = StripePaymentIntentSnapshot(
            payment_intent_id=sync_pi,
            status="processing",
            amount_cents=sync_cents,
            currency="EUR",
            client_secret=sync_data["client_secret"],
            order_id_metadata=sync_oid,
        )
        proc_sync = await client.post(f"/api/v1/orders/{sync_oid}/sync-payment", headers=sync_hdr)
        assert proc_sync.status_code == 200
        assert proc_sync.json()["status"] == "PENDING_PAYMENT"

        # Stripe succeeds; concurrent sync-payment + webhook converge cleanly to CONFIRMED
        gateway.intents[sync_pi] = StripePaymentIntentSnapshot(
            payment_intent_id=sync_pi,
            status="succeeded",
            amount_cents=sync_cents,
            currency="EUR",
            client_secret=sync_data["client_secret"],
            order_id_metadata=sync_oid,
            amount_received_cents=sync_cents,
        )
        sync_wh_raw = json.dumps(
            {
                "id": "evt_pg_sync_race",
                "type": "payment_intent.succeeded",
                "data": {
                    "object": {
                        "id": sync_pi,
                        "amount": sync_cents,
                        "amount_received": sync_cents,
                        "currency": "eur",
                        "metadata": {"order_id": sync_oid},
                    }
                },
            }
        ).encode("utf-8")
        res_sync, res_wh = await asyncio.gather(
            client.post(f"/api/v1/orders/{sync_oid}/sync-payment", headers=sync_hdr),
            client.post(
                "/api/v1/webhooks/stripe",
                content=sync_wh_raw,
                headers={
                    "Stripe-Signature": _sign_stripe_event(
                        sync_wh_raw, ts=int(datetime.now(UTC).timestamp())
                    )
                },
            ),
        )
        assert res_sync.status_code == 200
        assert res_wh.status_code == 200

        async with engine.connect() as conn:
            final_order_status = await conn.scalar(
                text("SELECT status FROM orders WHERE id = :oid"),
                {"oid": UUID(sync_oid)},
            )
            inv_row = (
                await conn.execute(
                    text(
                        "SELECT on_hand_qty, reserved_qty "
                        "FROM inventory_items WHERE product_id = :pid"
                    ),
                    {"pid": sync_prod_id},
                )
            ).one()
            assert final_order_status == "CONFIRMED"
            assert inv_row[0] == Decimal("3.000")
            assert inv_row[1] == Decimal("0.000")


@pytest.mark.integration
async def test_postgres_local_simulation_and_seed_idempotency(
    migrated_db: Settings,
) -> None:
    from scripts.seed_local_dev import LOCAL_SEED_CREDENTIALS, seed_local_database

    local_settings = Settings(
        app_env="local",
        enable_local_payment_simulation=True,
        database_url=migrated_db.database_url,
    )
    first_seed = await seed_local_database(local_settings)
    second_seed = await seed_local_database(local_settings)
    assert first_seed["products_seeded"] == 6
    assert second_seed["products_seeded"] == 6
    assert first_seed["slots_ensured"] == 18

    app = create_app(local_settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        login = await client.post(
            "/api/v1/auth/login",
            json={
                "email": LOCAL_SEED_CREDENTIALS["customer_email"],
                "password": LOCAL_SEED_CREDENTIALS["customer_password"],
            },
        )
        assert login.status_code == 200
        hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

        cfg = await client.get("/api/v1/checkout/config", headers=hdr)
        assert cfg.status_code == 200
        assert cfg.json()["payment_mode"] == "LOCAL_SIMULATED"
        assert cfg.json()["local_simulation_enabled"] is True

        prods = await client.get("/api/v1/products")
        assert prods.status_code == 200
        milk_id = prods.json()["items"][0]["id"]
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": milk_id, "quantity": "8"},
                headers=hdr,
            )
        ).status_code == 200

        addrs = await client.get("/api/v1/customers/me/addresses", headers=hdr)
        slots = await client.get("/api/v1/slots?type=DELIVERY", headers=hdr)
        addr_id = addrs.json()[0]["id"]
        slot_id = slots.json()["items"][0]["id"]

        conf = await client.post(
            "/api/v1/checkout/confirm",
            json={"fulfilment_type": "DELIVERY", "slot_id": slot_id, "address_id": addr_id},
            headers={**hdr, "Idempotency-Key": "pg-local-sim-1"},
        )
        assert conf.status_code == 201
        order_id = conf.json()["order_id"]
        assert conf.json()["payment_intent_id"].startswith("pi_sim_")

        sim = await client.post(
            f"/api/v1/orders/{order_id}/simulate-payment",
            json={"outcome": "succeeded"},
            headers=hdr,
        )
        assert sim.status_code == 200
        sim_data = sim.json()
        assert sim_data["status"] == "CONFIRMED"
        assert sim_data["payment"]["status"] == "SUCCEEDED"
        assert sim_data["payment"]["stripe_payment_intent_id"].startswith("pi_sim_")

        engine = app.state.db_engine
        async with engine.connect() as conn:
            sim_audits = await conn.scalar(
                text(
                    "SELECT count(*) FROM audit_logs "
                    "WHERE entity_id = :oid AND action = 'LOCAL_SIMULATED_PAYMENT_EXECUTED'"
                ),
                {"oid": UUID(order_id)},
            )
            assert sim_audits == 1


@pytest.mark.integration
async def test_postgres_seed_local_database_is_non_destructive_and_supports_opt_in_refresh(
    migrated_db: Settings,
) -> None:
    from app.core.database import create_db_engine
    from scripts.seed_local_dev import seed_local_database

    local_settings = Settings(
        app_env="local",
        database_url=migrated_db.database_url,
    )
    first = await seed_local_database(local_settings)
    assert first["catalogue_refreshed"] is False

    engine = create_db_engine(local_settings)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE store_settings "
                    "SET store_name = 'Custom Cork Market', "
                    "delivery_fee_eur = 6.95, "
                    "free_delivery_threshold_eur = 75.00, "
                    "delivery_vat_mode = 'PROPORTIONAL', "
                    "allowed_eircode_prefixes = ARRAY['T12', 'T23'] "
                    "WHERE id = 1"
                )
            )
            await conn.execute(
                text(
                    "UPDATE tax_categories "
                    "SET name = 'Custom Standard', rate = 0.2100 "
                    "WHERE code = 'STANDARD_23'"
                )
            )
            milk_id = await conn.scalar(text("SELECT id FROM products WHERE sku = 'IE-DAIRY-001'"))
            assert milk_id is not None
            await conn.execute(
                text(
                    "UPDATE products "
                    "SET name = 'Custom Whole Milk 2L', unit_price_incl_vat = 3.75 "
                    "WHERE id = :pid"
                ),
                {"pid": milk_id},
            )
            await conn.execute(
                text("UPDATE inventory_items SET on_hand_qty = 19.000 WHERE product_id = :pid"),
                {"pid": milk_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO inventory_movements "
                    "(id, product_id, delta_qty, reason, reference_id, note, created_at) "
                    "VALUES (gen_random_uuid(), :pid, -41.000, 'STOCK_TAKE', "
                    "NULL, 'Stock count correction', now())"
                ),
                {"pid": milk_id},
            )

        # Default rerun must preserve store settings, tax settings, prices, inventory, movements
        second = await seed_local_database(local_settings)
        assert second["catalogue_refreshed"] is False

        async with engine.connect() as conn:
            s_row = (
                await conn.execute(
                    text(
                        "SELECT store_name, delivery_fee_eur, free_delivery_threshold_eur, "
                        "delivery_vat_mode, allowed_eircode_prefixes "
                        "FROM store_settings WHERE id = 1"
                    )
                )
            ).one()
            assert s_row[0] == "Custom Cork Market"
            assert s_row[1] == Decimal("6.95")
            assert s_row[2] == Decimal("75.00")
            assert s_row[3] == "PROPORTIONAL"
            assert list(s_row[4]) == ["T12", "T23"]

            t_row = (
                await conn.execute(
                    text("SELECT name, rate FROM tax_categories WHERE code = 'STANDARD_23'")
                )
            ).one()
            assert t_row[0] == "Custom Standard"
            assert t_row[1] == Decimal("0.2100")

            p_row = (
                await conn.execute(
                    text(
                        "SELECT name, unit_price_incl_vat FROM products WHERE sku = 'IE-DAIRY-001'"
                    )
                )
            ).one()
            assert p_row[0] == "Custom Whole Milk 2L"
            assert p_row[1] == Decimal("3.75")

            on_hand = await conn.scalar(
                text("SELECT on_hand_qty FROM inventory_items WHERE product_id = :pid"),
                {"pid": milk_id},
            )
            assert on_hand == Decimal("19.000")
            mov_count = await conn.scalar(
                text("SELECT count(*) FROM inventory_movements WHERE product_id = :pid"),
                {"pid": milk_id},
            )
            assert mov_count == 1

        # Opt-in refresh_catalogue=True updates catalogue fields only; settings/inventory preserved
        refreshed = await seed_local_database(local_settings, refresh_catalogue=True)
        assert refreshed["catalogue_refreshed"] is True

        async with engine.connect() as conn:
            p_after = (
                await conn.execute(
                    text(
                        "SELECT name, unit_price_incl_vat FROM products WHERE sku = 'IE-DAIRY-001'"
                    )
                )
            ).one()
            assert p_after[0] == "Organic Irish Whole Milk 2L"
            assert p_after[1] == Decimal("2.45")

            s_after = (
                await conn.execute(
                    text("SELECT store_name, delivery_fee_eur FROM store_settings WHERE id = 1")
                )
            ).one()
            assert s_after[0] == "Custom Cork Market"
            assert s_after[1] == Decimal("6.95")

            on_hand_after = await conn.scalar(
                text("SELECT on_hand_qty FROM inventory_items WHERE product_id = :pid"),
                {"pid": milk_id},
            )
            assert on_hand_after == Decimal("19.000")
            mov_after = await conn.scalar(
                text("SELECT count(*) FROM inventory_movements WHERE product_id = :pid"),
                {"pid": milk_id},
            )
            assert mov_after == 1
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_local_simulation_durability_restart_locking_and_conflicts(
    migrated_db: Settings,
) -> None:
    from app.core.exceptions import ConflictError, NotFoundError
    from app.modules.checkout.gateway import LocalSimulatedPaymentGateway
    from scripts.seed_local_dev import LOCAL_SEED_CREDENTIALS, seed_local_database

    local_settings = Settings(
        app_env="local",
        enable_local_payment_simulation=True,
        database_url=migrated_db.database_url,
    )
    await seed_local_database(local_settings)

    # App instance 1 creates checkout & persisted local simulated PaymentIntent
    app1 = create_app(local_settings)
    async with (
        app1.router.lifespan_context(app1),
        AsyncClient(
            transport=ASGITransport(app=app1),
            base_url="http://testserver",
        ) as client1,
    ):
        login = await client1.post(
            "/api/v1/auth/login",
            json={
                "email": LOCAL_SEED_CREDENTIALS["customer_email"],
                "password": LOCAL_SEED_CREDENTIALS["customer_password"],
            },
        )
        assert login.status_code == 200
        hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}
        prods = await client1.get("/api/v1/products")
        milk_id = prods.json()["items"][0]["id"]
        assert (
            await client1.post(
                "/api/v1/cart/items",
                json={"product_id": milk_id, "quantity": "8"},
                headers=hdr,
            )
        ).status_code == 200
        addrs = await client1.get("/api/v1/customers/me/addresses", headers=hdr)
        slots = await client1.get("/api/v1/slots?type=DELIVERY", headers=hdr)
        conf = await client1.post(
            "/api/v1/checkout/confirm",
            json={
                "fulfilment_type": "DELIVERY",
                "slot_id": slots.json()["items"][0]["id"],
                "address_id": addrs.json()[0]["id"],
            },
            headers={**hdr, "Idempotency-Key": "pg-sim-restart-1"},
        )
        assert conf.status_code == 201
        order_id = conf.json()["order_id"]
        pi_id = conf.json()["payment_intent_id"]
        total_cents = to_stripe_cents(Decimal(conf.json()["total_amount"]))

    # App instance 2 (after full restart) retrieves & validates persisted simulated intent
    app2 = create_app(local_settings)
    async with (
        app2.router.lifespan_context(app2),
        AsyncClient(
            transport=ASGITransport(app=app2),
            base_url="http://testserver",
        ) as client2,
    ):
        restarted_gw = LocalSimulatedPaymentGateway(
            app_env="local",
            uow_factory=lambda: SqlAlchemyUnitOfWork(app2.state.session_factory),
        )
        snap = await restarted_gw.retrieve_payment_intent(payment_intent_id=pi_id)
        assert snap is not None
        assert snap.status == "requires_payment_method"
        assert snap.order_id_metadata == order_id
        assert snap.amount_cents == total_cents

        # Missing / mismatched simulated intents rejected
        with pytest.raises(NotFoundError) as missing_exc:
            await restarted_gw.simulate_payment_outcome(
                payment_intent_id=f"pi_sim_{uuid4()}",
                order_id=UUID(order_id),
                amount_cents=total_cents,
                outcome="succeeded",
            )
        assert missing_exc.value.code == "SIMULATED_PAYMENT_INTENT_NOT_FOUND"

        with pytest.raises(ConflictError) as mismatch_exc:
            await restarted_gw.simulate_payment_outcome(
                payment_intent_id=pi_id,
                order_id=UUID(order_id),
                amount_cents=total_cents - 10,
                outcome="succeeded",
            )
        assert mismatch_exc.value.code == "PAYMENT_VERIFICATION_MISMATCH"

        # Sync works across restart without confirming unsimulated intent
        sync_before = await client2.post(f"/api/v1/orders/{order_id}/sync-payment", headers=hdr)
        assert sync_before.status_code == 200
        assert sync_before.json()["status"] == "PENDING_PAYMENT"

        # Concurrent duplicate simulate requests converge idempotently under DB locking
        r1, r2 = await asyncio.gather(
            client2.post(
                f"/api/v1/orders/{order_id}/simulate-payment",
                json={"outcome": "succeeded"},
                headers=hdr,
            ),
            client2.post(
                f"/api/v1/orders/{order_id}/simulate-payment",
                json={"outcome": "succeeded"},
                headers=hdr,
            ),
        )
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r1.json()["status"] == "CONFIRMED"
        assert r2.json()["status"] == "CONFIRMED"

        # Conflicting transition succeeded -> canceled rejected with 409
        conflicting = await client2.post(
            f"/api/v1/orders/{order_id}/simulate-payment",
            json={"outcome": "canceled"},
            headers=hdr,
        )
        assert conflicting.status_code == 409

        async with app2.state.db_engine.connect() as conn:
            sim_audits = await conn.scalar(
                text(
                    "SELECT count(*) FROM audit_logs "
                    "WHERE entity_id = :oid AND action = 'LOCAL_SIMULATED_PAYMENT_EXECUTED'"
                ),
                {"oid": UUID(order_id)},
            )
            movements = await conn.scalar(
                text(
                    "SELECT count(*) FROM inventory_movements "
                    "WHERE reference_id = :oid AND reason = 'ORDER_COMMIT'"
                ),
                {"oid": UUID(order_id)},
            )
            outbox = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"order_confirmed:{order_id}"},
            )
            assert sim_audits == 1
            assert movements == 1
            assert outbox == 1


@pytest.mark.integration
async def test_postgres_sync_payment_cancellation_expiry_and_webhook_races(
    migrated_db: Settings,
) -> None:
    class _BarrierPostgresGateway(_PostgresStripeGateway):
        def __init__(self) -> None:
            super().__init__()
            self.entered = asyncio.Event()
            self.release = asyncio.Event()
            self.pause_next = False
            self.pause_snapshot_override: StripePaymentIntentSnapshot | None = None

        async def retrieve_payment_intent(
            self, *, payment_intent_id: str
        ) -> StripePaymentIntentSnapshot | None:
            if self.pause_next:
                self.pause_next = False
                override = self.pause_snapshot_override
                self.pause_snapshot_override = None
                self.entered.set()
                await self.release.wait()
                if override is not None:
                    return override
            return await super().retrieve_payment_intent(payment_intent_id=payment_intent_id)

    gateway = _BarrierPostgresGateway()
    app = create_app(migrated_db)
    app.dependency_overrides[get_payment_gateway] = lambda: gateway

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        engine = app.state.db_engine
        hasher = PasswordHasher()
        cust_uid = uuid4()
        profile_id = uuid4()
        tax_id = uuid4()
        cat_id = uuid4()
        prod_id = uuid4()
        slot_id = uuid4()
        now = datetime.now(UTC)

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'syncrace@pg.ie', :ph, 'CUSTOMER', true)"
                ),
                {"id": cust_uid, "ph": hasher.hash_password("RacePass123!")},
            )
            await conn.execute(
                text(
                    "INSERT INTO customer_profiles "
                    "(id, user_id, first_name, last_name, phone, default_substitution_pref) "
                    "VALUES (:id, :uid, 'Race', 'Tester', '+353870009999', 'ALLOW_SIMILAR')"
                ),
                {"id": profile_id, "uid": cust_uid},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) "
                    "VALUES (:id, 'STANDARD_23', 'Standard', 0.2300, true)"
                ),
                {"id": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, min_order_eur, delivery_fee_eur, collection_fee_eur, "
                    "delivery_vat_mode, vat_rounding_mode, tax_config_confirmed, tax_confirmed_at, "
                    "allowed_eircode_prefixes) "
                    "VALUES (1, 'PG Store', 0.00, 0.00, 0.00, 'STANDARD_23', 'LINE_LEVEL', "
                    "true, :now, ARRAY['D02'])"
                ),
                {"now": now},
            )
            await conn.execute(
                text(
                    "INSERT INTO categories (id, name, slug, sort_order, is_active) "
                    "VALUES (:id, 'Snacks', 'snacks', 1, true)"
                ),
                {"id": cat_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO products "
                    "(id, category_id, tax_category_id, sku, name, slug, pricing_unit, "
                    "unit_display_label, unit_price_incl_vat, deposit_amount_eur, is_active) "
                    "VALUES (:id, :cid, :tid, 'RACE-01', 'Race Bar', 'race-bar', 'UNIT', "
                    "'each', 5.00, 0.00, true)"
                ),
                {"id": prod_id, "cid": cat_id, "tid": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO inventory_items (product_id, on_hand_qty, reserved_qty, version) "
                    "VALUES (:pid, 10.000, 0.000, 1)"
                ),
                {"pid": prod_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO fulfilment_slots "
                    "(id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders, "
                    "reserved_count, is_blocked) "
                    "VALUES (:id, 'COLLECTION', :sdate, :st, :en, :cut, 20, 0, false)"
                ),
                {
                    "id": slot_id,
                    "sdate": (now + timedelta(days=1)).date(),
                    "st": now + timedelta(days=1),
                    "en": now + timedelta(days=1, hours=2),
                    "cut": now + timedelta(days=1) - timedelta(hours=1),
                },
            )

        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "syncrace@pg.ie", "password": "RacePass123!"},
        )
        hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # Case 1: Order confirmed by webhook while sync is awaiting Stripe retrieve
        await client.post(
            "/api/v1/cart/items", json={"product_id": str(prod_id), "quantity": "2"}, headers=hdr
        )
        conf1 = (
            await client.post(
                "/api/v1/checkout/confirm",
                json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
                headers={**hdr, "Idempotency-Key": "pg-race-wh-1"},
            )
        ).json()
        o1 = conf1["order_id"]
        pi1 = conf1["payment_intent_id"]
        c1_cents = to_stripe_cents(Decimal(conf1["total_amount"]))
        gateway.intents[pi1] = StripePaymentIntentSnapshot(
            payment_intent_id=pi1,
            status="succeeded",
            amount_cents=c1_cents,
            currency="EUR",
            client_secret=conf1["client_secret"],
            order_id_metadata=o1,
            amount_received_cents=c1_cents,
        )
        gateway.pause_next = True
        sync_task1 = asyncio.create_task(
            client.post(f"/api/v1/orders/{o1}/sync-payment", headers=hdr)
        )
        await gateway.entered.wait()

        wh_raw = json.dumps(
            {
                "id": "evt_pg_barrier_wh_1",
                "type": "payment_intent.succeeded",
                "data": {
                    "object": {
                        "id": pi1,
                        "amount": c1_cents,
                        "amount_received": c1_cents,
                        "currency": "eur",
                        "metadata": {"order_id": o1},
                    }
                },
            }
        ).encode("utf-8")
        wh_resp = await client.post(
            "/api/v1/webhooks/stripe",
            content=wh_raw,
            headers={
                "Stripe-Signature": _sign_stripe_event(
                    wh_raw, ts=int(datetime.now(UTC).timestamp())
                )
            },
        )
        assert wh_resp.status_code == 200
        assert wh_resp.json()["outcome"] == "order_confirmed"

        gateway.release.set()
        sync_res1 = await sync_task1
        assert sync_res1.status_code == 200
        assert sync_res1.json()["status"] == "CONFIRMED"

        async with engine.connect() as conn:
            mov1 = await conn.scalar(
                text(
                    "SELECT count(*) FROM inventory_movements "
                    "WHERE reference_id = :oid AND reason = 'ORDER_COMMIT'"
                ),
                {"oid": UUID(o1)},
            )
            out1 = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"order_confirmed:{o1}"},
            )
            assert mov1 == 1
            assert out1 == 1

        # Case 2: Order expires and is cancelled while sync has retrieved 'succeeded'
        await client.post(
            "/api/v1/cart/items", json={"product_id": str(prod_id), "quantity": "2"}, headers=hdr
        )
        conf2 = (
            await client.post(
                "/api/v1/checkout/confirm",
                json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
                headers={**hdr, "Idempotency-Key": "pg-race-exp-2"},
            )
        ).json()
        o2 = conf2["order_id"]
        pi2 = conf2["payment_intent_id"]
        c2_cents = to_stripe_cents(Decimal(conf2["total_amount"]))

        gateway.intents[pi2] = StripePaymentIntentSnapshot(
            payment_intent_id=pi2,
            status="succeeded",
            amount_cents=c2_cents,
            currency="EUR",
            client_secret=conf2["client_secret"],
            order_id_metadata=o2,
            amount_received_cents=c2_cents,
        )
        gateway.entered.clear()
        gateway.release.clear()
        gateway.pause_next = True
        sync_task2 = asyncio.create_task(
            client.post(f"/api/v1/orders/{o2}/sync-payment", headers=hdr)
        )
        await gateway.entered.wait()

        # Simulate expiry + cancellation completing while sync holds pre-expiry snapshot
        cancel_raw = json.dumps(
            {
                "id": "evt_pg_barrier_cancel_2",
                "type": "payment_intent.canceled",
                "data": {
                    "object": {
                        "id": pi2,
                        "amount": c2_cents,
                        "currency": "eur",
                        "metadata": {"order_id": o2},
                    }
                },
            }
        ).encode("utf-8")
        cancel_resp = await client.post(
            "/api/v1/webhooks/stripe",
            content=cancel_raw,
            headers={
                "Stripe-Signature": _sign_stripe_event(
                    cancel_raw, ts=int(datetime.now(UTC).timestamp())
                )
            },
        )
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["outcome"] == "holds_released"

        gateway.release.set()
        sync_res2 = await sync_task2
        assert sync_res2.status_code == 200
        assert sync_res2.json()["status"] == "CANCELLED"
        assert sync_res2.json()["payment"]["status"] == "REFUNDED"

        async with engine.connect() as conn:
            inv_after = (
                await conn.execute(
                    text(
                        "SELECT on_hand_qty, reserved_qty "
                        "FROM inventory_items WHERE product_id = :pid"
                    ),
                    {"pid": prod_id},
                )
            ).one()
            # Only order 1 deducted 2 units from 10.000 -> 8.000; order 2 holds released
            assert inv_after[0] == Decimal("8.000")
            assert inv_after[1] == Decimal("0.000")
            mov2 = await conn.scalar(
                text("SELECT count(*) FROM inventory_movements WHERE reference_id = :oid"),
                {"oid": UUID(o2)},
            )
            refund2 = await conn.scalar(
                text(
                    "SELECT count(*) FROM refunds "
                    "WHERE order_id = :oid AND reason = 'EXPIRY_RACE_AUTO_REFUND' "
                    "AND status = 'SUCCEEDED'"
                ),
                {"oid": UUID(o2)},
            )
            assert mov2 == 0
            assert refund2 == 1

        # Case 3: Order expires via recover_stale_payments while sync holds 'processing'
        await client.post(
            "/api/v1/cart/items", json={"product_id": str(prod_id), "quantity": "2"}, headers=hdr
        )
        conf3 = (
            await client.post(
                "/api/v1/checkout/confirm",
                json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
                headers={**hdr, "Idempotency-Key": "pg-race-exp-3"},
            )
        ).json()
        o3 = conf3["order_id"]
        pi3 = conf3["payment_intent_id"]
        c3_cents = to_stripe_cents(Decimal(conf3["total_amount"]))
        gateway.intents[pi3] = StripePaymentIntentSnapshot(
            payment_intent_id=pi3,
            status="requires_payment_method",
            amount_cents=c3_cents,
            currency="EUR",
            client_secret=conf3["client_secret"],
            order_id_metadata=o3,
        )
        gateway.pause_snapshot_override = StripePaymentIntentSnapshot(
            payment_intent_id=pi3,
            status="processing",
            amount_cents=c3_cents,
            currency="EUR",
            client_secret=conf3["client_secret"],
            order_id_metadata=o3,
        )
        gateway.entered.clear()
        gateway.release.clear()
        gateway.pause_next = True
        sync_task3 = asyncio.create_task(
            client.post(f"/api/v1/orders/{o3}/sync-payment", headers=hdr)
        )
        await gateway.entered.wait()

        # Expire reservation & run stale payment recovery while sync is outside DB locks
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE stock_reservations SET expires_at = :past WHERE order_id = :oid"),
                {"past": now - timedelta(minutes=20), "oid": UUID(o3)},
            )
        lifecycle = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(app.state.session_factory),
            gateway=gateway,
            webhook_secret=_WEBHOOK_SECRET,
        )
        rec_summary = await lifecycle.recover_stale_payments()
        assert rec_summary.expired_released == 1

        gateway.release.set()
        sync_res3 = await sync_task3
        assert sync_res3.status_code == 200
        assert sync_res3.json()["status"] == "CANCELLED"
        assert sync_res3.json()["payment"]["status"] == "CANCELLED"

        async with engine.connect() as conn:
            res3_statuses = (
                await conn.scalars(
                    text("SELECT status FROM stock_reservations WHERE order_id = :oid"),
                    {"oid": UUID(o3)},
                )
            ).all()
            assert list(res3_statuses) == ["EXPIRED"]
            inv_final = (
                await conn.execute(
                    text(
                        "SELECT on_hand_qty, reserved_qty "
                        "FROM inventory_items WHERE product_id = :pid"
                    ),
                    {"pid": prod_id},
                )
            ).one()
            assert inv_final[0] == Decimal("8.000")
            assert inv_final[1] == Decimal("0.000")


@pytest.mark.integration
async def test_postgres_pending_refund_recovery_convergence_mismatch_and_notifications(
    migrated_db: Settings,
) -> None:
    app = create_app(migrated_db)
    gateway = _PostgresStripeGateway()
    app.dependency_overrides[get_payment_gateway] = lambda: gateway
    clock = {"now": datetime.now(UTC)}

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        engine = app.state.db_engine
        hasher = PasswordHasher()
        cust_uid = uuid4()
        profile_id = uuid4()
        tax_id = uuid4()
        cat_id = uuid4()
        prod_id = uuid4()
        slot_id = uuid4()

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'refundrec@pg.ie', :ph, 'CUSTOMER', true)"
                ),
                {"id": cust_uid, "ph": hasher.hash_password("RefundPass123!")},
            )
            await conn.execute(
                text(
                    "INSERT INTO customer_profiles "
                    "(id, user_id, first_name, last_name, phone, default_substitution_pref) "
                    "VALUES (:id, :uid, 'Refund', 'Tester', '+353870007777', 'ALLOW_SIMILAR')"
                ),
                {"id": profile_id, "uid": cust_uid},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) "
                    "VALUES (:id, 'STANDARD_23', 'Standard', 0.2300, true)"
                ),
                {"id": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, min_order_eur, delivery_fee_eur, collection_fee_eur, "
                    "delivery_vat_mode, vat_rounding_mode, tax_config_confirmed, tax_confirmed_at, "
                    "allowed_eircode_prefixes) "
                    "VALUES (1, 'PG Store', 0.00, 0.00, 0.00, 'STANDARD_23', 'LINE_LEVEL', "
                    "true, :now, ARRAY['D02'])"
                ),
                {"now": clock["now"]},
            )
            await conn.execute(
                text(
                    "INSERT INTO categories (id, name, slug, sort_order, is_active) "
                    "VALUES (:id, 'Dairy', 'dairy-pg', 1, true)"
                ),
                {"id": cat_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO products "
                    "(id, category_id, tax_category_id, sku, name, slug, pricing_unit, "
                    "unit_display_label, unit_price_incl_vat, deposit_amount_eur, is_active) "
                    "VALUES (:id, :cid, :tid, 'PG-REC-1', 'Recovery Milk', 'rec-milk', "
                    "'UNIT', 'each', 10.00, 0.00, true)"
                ),
                {"id": prod_id, "cid": cat_id, "tid": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO inventory_items (product_id, on_hand_qty, reserved_qty, version) "
                    "VALUES (:pid, 20.000, 0.000, 1)"
                ),
                {"pid": prod_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO fulfilment_slots "
                    "(id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders, "
                    "reserved_count, is_blocked) "
                    "VALUES (:id, 'COLLECTION', :sdate, :st, :en, :cut, 20, 0, false)"
                ),
                {
                    "id": slot_id,
                    "sdate": (clock["now"] + timedelta(days=2)).date(),
                    "st": clock["now"] + timedelta(days=2),
                    "en": clock["now"] + timedelta(days=2, hours=2),
                    "cut": clock["now"] + timedelta(days=2) - timedelta(hours=1),
                },
            )

        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "refundrec@pg.ie", "password": "RefundPass123!"},
        )
        hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

        async def _confirm_paid_order(key: str) -> tuple[UUID, str, int]:
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(prod_id), "quantity": "1"},
                headers=hdr,
            )
            conf = (
                await client.post(
                    "/api/v1/checkout/confirm",
                    json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
                    headers={**hdr, "Idempotency-Key": key},
                )
            ).json()
            oid = conf["order_id"]
            pi_id = conf["payment_intent_id"]
            amt_cents = to_stripe_cents(Decimal(conf["total_amount"]))
            gateway.intents[pi_id] = StripePaymentIntentSnapshot(
                payment_intent_id=pi_id,
                status="succeeded",
                amount_cents=amt_cents,
                currency="EUR",
                client_secret=conf["client_secret"],
                order_id_metadata=oid,
                amount_received_cents=amt_cents,
            )
            sync_resp = await client.post(f"/api/v1/orders/{oid}/sync-payment", headers=hdr)
            assert sync_resp.status_code == 200
            return UUID(oid), pi_id, amt_cents

        lifecycle = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(app.state.session_factory),
            gateway=gateway,
            webhook_secret=_WEBHOOK_SECRET,
            now_fn=lambda: clock["now"],
        )

        # Case 1: Stripe returns "pending" on cancel, webhook lost -> worker polls retrieve_refund
        o1, pi1, cents1 = await _confirm_paid_order("pg-rec-ord-1")
        gateway.next_refund_status = "pending"
        cancel1 = await client.post(
            f"/api/v1/orders/{o1}/cancel",
            json={"reason": "Plans changed"},
            headers={**hdr, "Idempotency-Key": "pg-cancel-1"},
        )
        assert cancel1.status_code == 200
        async with engine.connect() as conn:
            row1 = (
                await conn.execute(
                    text("SELECT id, stripe_refund_id, status FROM refunds WHERE order_id = :oid"),
                    {"oid": o1},
                )
            ).one()
            pmt1 = (
                await conn.execute(
                    text("SELECT status, amount_refunded FROM payments WHERE order_id = :oid"),
                    {"oid": o1},
                )
            ).one()
            cancel_mail_cnt = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"order_cancelled:{o1}"},
            )
        assert row1[1] is not None
        assert row1[2] == "PENDING"
        assert pmt1[0] == "SUCCEEDED"
        assert pmt1[1] == Decimal("0.00")
        assert cancel_mail_cnt == 0

        # Worker checks while still pending -> 0 extra create_refund calls
        clock["now"] = clock["now"] + timedelta(minutes=2)
        calls_before_poll = gateway.refund_calls
        summary_still_pend = await lifecycle.recover_stale_payments()
        assert summary_still_pend.reconciled_pending_refunds == 0
        assert gateway.refund_calls == calls_before_poll
        assert gateway.retrieve_refund_calls == 1

        # Stripe converges to succeeded (without webhook) -> worker finalizes + emits email
        stored_re_1 = row1[1]
        gateway.refunds[stored_re_1] = StripeRefundSnapshot(
            stripe_refund_id=stored_re_1,
            payment_intent_id=pi1,
            status="succeeded",
            amount_cents=cents1,
            currency="EUR",
            idempotency_key_metadata=f"refund_{row1[0]}",
        )
        summary_done = await lifecycle.recover_stale_payments()
        assert summary_done.reconciled_pending_refunds == 1
        assert gateway.refund_calls == calls_before_poll
        assert gateway.retrieve_refund_calls == 2
        async with engine.connect() as conn:
            row1_after = (
                await conn.execute(
                    text("SELECT status, locked_by FROM refunds WHERE id = :rid"),
                    {"rid": row1[0]},
                )
            ).one()
            pmt1_after = (
                await conn.execute(
                    text("SELECT status, amount_refunded FROM payments WHERE order_id = :oid"),
                    {"oid": o1},
                )
            ).one()
            cancel_mail_after = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"order_cancelled:{o1}"},
            )
        assert row1_after[0] == "SUCCEEDED"
        assert row1_after[1] is None
        assert pmt1_after[0] == "REFUNDED"
        assert pmt1_after[1] == Decimal("10.00")
        assert cancel_mail_after == 1

        # Case 2: Pending refund with stored ID converges to failed -> marks FAILED, 0 email
        gateway.next_refund_status = "pending"
        o2, pi2, cents2 = await _confirm_paid_order("pg-rec-ord-2")
        cancel2 = await client.post(
            f"/api/v1/orders/{o2}/cancel",
            json={"reason": "Second cancel"},
            headers={**hdr, "Idempotency-Key": "pg-cancel-2"},
        )
        assert cancel2.status_code == 200
        async with engine.connect() as conn:
            row2 = (
                await conn.execute(
                    text("SELECT id, stripe_refund_id FROM refunds WHERE order_id = :oid"),
                    {"oid": o2},
                )
            ).one()
        gateway.refunds[row2[1]] = StripeRefundSnapshot(
            stripe_refund_id=row2[1],
            payment_intent_id=pi2,
            status="failed",
            amount_cents=cents2,
            currency="EUR",
        )
        clock["now"] = clock["now"] + timedelta(minutes=2)
        summary_fail = await lifecycle.recover_stale_payments()
        assert summary_fail.failed_pending_refunds == 1
        async with engine.connect() as conn:
            row2_status = await conn.scalar(
                text("SELECT status FROM refunds WHERE id = :rid"), {"rid": row2[0]}
            )
            pmt2_amt = await conn.scalar(
                text("SELECT amount_refunded FROM payments WHERE order_id = :oid"), {"oid": o2}
            )
            mail2_cnt = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"order_cancelled:{o2}"},
            )
        assert row2_status == "FAILED"
        assert pmt2_amt == Decimal("0.00")
        assert mail2_cnt == 0

        # Case 3: Ambiguous create_refund timeout (stripe_refund_id=NULL in DB) reconciled by key
        o3, _pi3, _c3 = await _confirm_paid_order("pg-rec-ord-3")
        gateway.next_refund_status = "succeeded"
        gateway.refund_uncertain = True
        gateway.record_refund_before_uncertain = True
        cancel3 = await client.post(
            f"/api/v1/orders/{o3}/cancel",
            json={"reason": "Network glitch"},
            headers={**hdr, "Idempotency-Key": "pg-cancel-3"},
        )
        assert cancel3.status_code == 200
        gateway.refund_uncertain = False
        gateway.record_refund_before_uncertain = False
        calls_after_ambig = gateway.refund_calls
        clock["now"] = clock["now"] + timedelta(minutes=2)
        summary_ambig = await lifecycle.recover_stale_payments()
        assert summary_ambig.reconciled_pending_refunds == 1
        assert gateway.refund_calls == calls_after_ambig
        assert gateway.find_refund_by_idempotency_calls == 1
        async with engine.connect() as conn:
            pmt3_after = (
                await conn.execute(
                    text("SELECT status, amount_refunded FROM payments WHERE order_id = :oid"),
                    {"oid": o3},
                )
            ).one()
            mail3_cnt = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"order_cancelled:{o3}"},
            )
        assert pmt3_after[0] == "REFUNDED"
        assert pmt3_after[1] == Decimal("10.00")
        assert mail3_cnt == 1

        # Case 4: AMOUNT_MISMATCH quarantines row and prevents blind retries in Postgres
        o4, _pi4, _c4 = await _confirm_paid_order("pg-rec-ord-4")
        gateway.next_refund_amount_delta_cents = -100
        cancel4 = await client.post(
            f"/api/v1/orders/{o4}/cancel",
            json={"reason": "Mismatch guard"},
            headers={**hdr, "Idempotency-Key": "pg-cancel-4"},
        )
        assert cancel4.status_code == 200
        gateway.next_refund_amount_delta_cents = 0
        async with engine.connect() as conn:
            row4 = (
                await conn.execute(
                    text("SELECT status, locked_by FROM refunds WHERE order_id = :oid"),
                    {"oid": o4},
                )
            ).one()
            pmt4_amt = await conn.scalar(
                text("SELECT amount_refunded FROM payments WHERE order_id = :oid"), {"oid": o4}
            )
        assert row4[0] == "PENDING"
        assert row4[1] == "quarantine:amount_mismatch"
        assert pmt4_amt == Decimal("0.00")

        calls_before_quarantined = (
            gateway.refund_calls,
            gateway.retrieve_refund_calls,
            gateway.find_refund_by_idempotency_calls,
        )
        clock["now"] = clock["now"] + timedelta(minutes=2)
        summary_quar = await lifecycle.recover_stale_payments()
        assert summary_quar.reconciled_pending_refunds == 0
        assert (
            gateway.refund_calls,
            gateway.retrieve_refund_calls,
            gateway.find_refund_by_idempotency_calls,
        ) == calls_before_quarantined


@pytest.mark.integration
async def test_postgres_payment_session_reservation_coverage_and_races(
    migrated_db: Settings,
) -> None:
    class _BarrierSessionPgGateway(_PostgresStripeGateway):
        def __init__(self) -> None:
            super().__init__()
            self.entered = asyncio.Event()
            self.release = asyncio.Event()
            self.pause_next = False

        async def retrieve_payment_intent(
            self, *, payment_intent_id: str
        ) -> StripePaymentIntentSnapshot | None:
            if self.pause_next:
                self.pause_next = False
                self.entered.set()
                await self.release.wait()
            return await super().retrieve_payment_intent(payment_intent_id=payment_intent_id)

    gateway = _BarrierSessionPgGateway()
    app = create_app(migrated_db)
    app.dependency_overrides[get_payment_gateway] = lambda: gateway

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        engine = app.state.db_engine
        hasher = PasswordHasher()
        cust_uid = uuid4()
        profile_id = uuid4()
        tax_id = uuid4()
        cat_id = uuid4()
        prod_a_id = uuid4()
        prod_b_id = uuid4()
        slot_id = uuid4()
        now = datetime.now(UTC)

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'paysess@pg.ie', :ph, 'CUSTOMER', true)"
                ),
                {"id": cust_uid, "ph": hasher.hash_password("SessPass123!")},
            )
            await conn.execute(
                text(
                    "INSERT INTO customer_profiles "
                    "(id, user_id, first_name, last_name, phone, default_substitution_pref) "
                    "VALUES (:id, :uid, 'Session', 'Tester', '+353870008888', 'ALLOW_SIMILAR')"
                ),
                {"id": profile_id, "uid": cust_uid},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) "
                    "VALUES (:id, 'STANDARD_23', 'Standard', 0.2300, true)"
                ),
                {"id": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, min_order_eur, delivery_fee_eur, collection_fee_eur, "
                    "delivery_vat_mode, vat_rounding_mode, tax_config_confirmed, tax_confirmed_at, "
                    "allowed_eircode_prefixes) "
                    "VALUES (1, 'PG Store', 0.00, 0.00, 0.00, 'STANDARD_23', 'LINE_LEVEL', "
                    "true, :now, ARRAY['D02'])"
                ),
                {"now": now},
            )
            await conn.execute(
                text(
                    "INSERT INTO categories (id, name, slug, sort_order, is_active) "
                    "VALUES (:id, 'Bakery', 'bakery-pg', 1, true)"
                ),
                {"id": cat_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO products "
                    "(id, category_id, tax_category_id, sku, name, slug, pricing_unit, "
                    "unit_display_label, unit_price_incl_vat, deposit_amount_eur, is_active) "
                    "VALUES "
                    "(:pa, :cid, :tid, 'SESS-A', 'Bread', 'sess-bread', 'UNIT', 'each', "
                    "4.00, 0.00, true), "
                    "(:pb, :cid, :tid, 'SESS-B', 'Jam', 'sess-jam', 'UNIT', 'each', "
                    "3.00, 0.00, true)"
                ),
                {"pa": prod_a_id, "pb": prod_b_id, "cid": cat_id, "tid": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO inventory_items (product_id, on_hand_qty, reserved_qty, version) "
                    "VALUES (:pa, 20.000, 0.000, 1), (:pb, 20.000, 0.000, 1)"
                ),
                {"pa": prod_a_id, "pb": prod_b_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO fulfilment_slots "
                    "(id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders, "
                    "reserved_count, is_blocked) "
                    "VALUES (:id, 'COLLECTION', :sdate, :st, :en, :cut, 20, 0, false)"
                ),
                {
                    "id": slot_id,
                    "sdate": (now + timedelta(days=2)).date(),
                    "st": now + timedelta(days=2),
                    "en": now + timedelta(days=2, hours=2),
                    "cut": now + timedelta(days=2) - timedelta(hours=1),
                },
            )

        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "paysess@pg.ie", "password": "SessPass123!"},
        )
        hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}

        await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(prod_a_id), "quantity": "2"},
            headers=hdr,
        )
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(prod_b_id), "quantity": "1"},
            headers=hdr,
        )
        conf1 = (
            await client.post(
                "/api/v1/checkout/confirm",
                json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
                headers={**hdr, "Idempotency-Key": "pg-sess-1"},
            )
        ).json()
        o1 = conf1["order_id"]

        # 1. Partial quantity reservation -> 409 RESERVATION_NOT_ACTIVE
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE stock_reservations SET qty = 1.000 "
                    "WHERE order_id = :oid AND product_id = :pa"
                ),
                {"oid": UUID(o1), "pa": prod_a_id},
            )
        r_partial = await client.get(f"/api/v1/orders/{o1}/payment-session", headers=hdr)
        assert r_partial.status_code == 409
        assert r_partial.json()["error"]["code"] == "RESERVATION_NOT_ACTIVE"

        # Restore quantity, expire only prod_b -> mixed active/expired -> 409 RESERVATION_NOT_ACTIVE
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE stock_reservations SET qty = 2.000 "
                    "WHERE order_id = :oid AND product_id = :pa"
                ),
                {"oid": UUID(o1), "pa": prod_a_id},
            )
            await conn.execute(
                text(
                    "UPDATE stock_reservations SET expires_at = :past "
                    "WHERE order_id = :oid AND product_id = :pb"
                ),
                {"oid": UUID(o1), "pb": prod_b_id, "past": now - timedelta(minutes=1)},
            )
        r_mixed = await client.get(f"/api/v1/orders/{o1}/payment-session", headers=hdr)
        assert r_mixed.status_code == 409
        assert r_mixed.json()["error"]["code"] == "RESERVATION_NOT_ACTIVE"

        # Missing reservation for prod_b -> 409 RESERVATION_NOT_ACTIVE
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM stock_reservations WHERE order_id = :oid AND product_id = :pb"),
                {"oid": UUID(o1), "pb": prod_b_id},
            )
        r_missing = await client.get(f"/api/v1/orders/{o1}/payment-session", headers=hdr)
        assert r_missing.status_code == 409
        assert r_missing.json()["error"]["code"] == "RESERVATION_NOT_ACTIVE"

        # 2. Race during Stripe retrieve: order expires -> Phase 3 rejects RESERVATION_NOT_ACTIVE
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(prod_a_id), "quantity": "1"},
            headers=hdr,
        )
        conf2 = (
            await client.post(
                "/api/v1/checkout/confirm",
                json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
                headers={**hdr, "Idempotency-Key": "pg-sess-2"},
            )
        ).json()
        o2 = conf2["order_id"]
        gateway.pause_next = True
        sess_task_exp = asyncio.create_task(
            client.get(f"/api/v1/orders/{o2}/payment-session", headers=hdr)
        )
        await gateway.entered.wait()
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE stock_reservations SET expires_at = :past WHERE order_id = :oid"),
                {"oid": UUID(o2), "past": now - timedelta(minutes=10)},
            )
        gateway.release.set()
        resp_exp = await sess_task_exp
        assert resp_exp.status_code == 409
        assert resp_exp.json()["error"]["code"] == "RESERVATION_NOT_ACTIVE"

        # 3. Race during Stripe retrieve: order canceled -> Phase 3 rejects state transition
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(prod_a_id), "quantity": "1"},
            headers=hdr,
        )
        conf3 = (
            await client.post(
                "/api/v1/checkout/confirm",
                json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
                headers={**hdr, "Idempotency-Key": "pg-sess-3"},
            )
        ).json()
        o3 = conf3["order_id"]
        gateway.entered.clear()
        gateway.release.clear()
        gateway.pause_next = True
        sess_task_cancel = asyncio.create_task(
            client.get(f"/api/v1/orders/{o3}/payment-session", headers=hdr)
        )
        await gateway.entered.wait()
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE orders SET status = 'CANCELLED' WHERE id = :oid"),
                {"oid": UUID(o3)},
            )
            await conn.execute(
                text("UPDATE payments SET status = 'CANCELLED' WHERE order_id = :oid"),
                {"oid": UUID(o3)},
            )
        gateway.release.set()
        resp_cancel = await sess_task_cancel
        assert resp_cancel.status_code == 409
        assert resp_cancel.json()["error"]["code"] == "ORDER_NOT_PENDING_PAYMENT"


@pytest.mark.integration
async def test_postgres_concurrent_refund_recovery_and_session_locking_no_duplicates(
    migrated_db: Settings,
) -> None:
    class _ConcurrentRecoveryPgGateway(_PostgresStripeGateway):
        def __init__(self) -> None:
            super().__init__()
            self.create_refund_entered = asyncio.Event()
            self.create_refund_release = asyncio.Event()
            self.pause_create_refund = False

        async def create_refund(
            self,
            *,
            payment_intent_id: str,
            amount_cents: int,
            reason: str,
            idempotency_key: str,
        ) -> StripeRefundResult:
            if self.pause_create_refund:
                self.pause_create_refund = False
                self.create_refund_entered.set()
                await self.create_refund_release.wait()
            return await super().create_refund(
                payment_intent_id=payment_intent_id,
                amount_cents=amount_cents,
                reason=reason,
                idempotency_key=idempotency_key,
            )

    app = create_app(migrated_db)
    gateway = _ConcurrentRecoveryPgGateway()
    app.dependency_overrides[get_payment_gateway] = lambda: gateway
    clock = {"now": datetime.now(UTC)}

    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        engine = app.state.db_engine
        hasher = PasswordHasher()
        cust_uid = uuid4()
        profile_id = uuid4()
        tax_id = uuid4()
        cat_id = uuid4()
        prod_id = uuid4()
        slot_id = uuid4()

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'conc@pg.ie', :ph, 'CUSTOMER', true)"
                ),
                {"id": cust_uid, "ph": hasher.hash_password("ConcPass123!")},
            )
            await conn.execute(
                text(
                    "INSERT INTO customer_profiles "
                    "(id, user_id, first_name, last_name, phone, default_substitution_pref) "
                    "VALUES (:id, :uid, 'Conc', 'Tester', '+353870006666', 'ALLOW_SIMILAR')"
                ),
                {"id": profile_id, "uid": cust_uid},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) "
                    "VALUES (:id, 'STANDARD_23', 'Standard', 0.2300, true)"
                ),
                {"id": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, min_order_eur, delivery_fee_eur, collection_fee_eur, "
                    "delivery_vat_mode, vat_rounding_mode, tax_config_confirmed, tax_confirmed_at, "
                    "allowed_eircode_prefixes) "
                    "VALUES (1, 'PG Store', 0.00, 0.00, 0.00, 'STANDARD_23', 'LINE_LEVEL', "
                    "true, :now, ARRAY['D02'])"
                ),
                {"now": clock["now"]},
            )
            await conn.execute(
                text(
                    "INSERT INTO categories (id, name, slug, sort_order, is_active) "
                    "VALUES (:id, 'Produce', 'produce-pg', 1, true)"
                ),
                {"id": cat_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO products "
                    "(id, category_id, tax_category_id, sku, name, slug, pricing_unit, "
                    "unit_display_label, unit_price_incl_vat, deposit_amount_eur, is_active) "
                    "VALUES (:id, :cid, :tid, 'PG-CONC-1', 'Conc Apples', 'conc-apples', "
                    "'UNIT', 'each', 8.00, 0.00, true)"
                ),
                {"id": prod_id, "cid": cat_id, "tid": tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO inventory_items (product_id, on_hand_qty, reserved_qty, version) "
                    "VALUES (:pid, 10.000, 0.000, 1)"
                ),
                {"pid": prod_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO fulfilment_slots "
                    "(id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders, "
                    "reserved_count, is_blocked) "
                    "VALUES (:id, 'COLLECTION', :sdate, :st, :en, :cut, 20, 0, false)"
                ),
                {
                    "id": slot_id,
                    "sdate": (clock["now"] + timedelta(days=2)).date(),
                    "st": clock["now"] + timedelta(days=2),
                    "en": clock["now"] + timedelta(days=2, hours=2),
                    "cut": clock["now"] + timedelta(days=2) - timedelta(hours=1),
                },
            )

        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "conc@pg.ie", "password": "ConcPass123!"},
        )
        hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}
        await client.post(
            "/api/v1/cart/items",
            json={"product_id": str(prod_id), "quantity": "1"},
            headers=hdr,
        )
        conf = (
            await client.post(
                "/api/v1/checkout/confirm",
                json={"fulfilment_type": "COLLECTION", "slot_id": str(slot_id)},
                headers={**hdr, "Idempotency-Key": "pg-conc-1"},
            )
        ).json()
        oid = UUID(conf["order_id"])
        pi_id = conf["payment_intent_id"]
        amt_cents = to_stripe_cents(Decimal(conf["total_amount"]))
        gateway.intents[pi_id] = StripePaymentIntentSnapshot(
            payment_intent_id=pi_id,
            status="succeeded",
            amount_cents=amt_cents,
            currency="EUR",
            client_secret=conf["client_secret"],
            order_id_metadata=str(oid),
            amount_received_cents=amt_cents,
        )
        sync_resp = await client.post(f"/api/v1/orders/{oid}/sync-payment", headers=hdr)
        assert sync_resp.status_code == 200

        # Insert stale PENDING refund and race two recovery workers concurrently
        pending_ref_id = uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO refunds (id, payment_id, order_id, stripe_refund_id, amount, "
                    "reason, status, created_at) "
                    "VALUES (:rid, (SELECT id FROM payments WHERE order_id = :oid), :oid, "
                    "NULL, 8.00, 'CUSTOMER_SELF_CANCEL', 'PENDING', :ts)"
                ),
                {"rid": pending_ref_id, "oid": oid, "ts": clock["now"] - timedelta(minutes=5)},
            )

        worker1 = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(app.state.session_factory),
            gateway=gateway,
            webhook_secret=_WEBHOOK_SECRET,
            now_fn=lambda: clock["now"],
        )
        worker2 = PaymentLifecycleService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(app.state.session_factory),
            gateway=gateway,
            webhook_secret=_WEBHOOK_SECRET,
            now_fn=lambda: clock["now"],
        )

        gateway.pause_create_refund = True
        task_w1 = asyncio.create_task(worker1.recover_stale_payments())
        await gateway.create_refund_entered.wait()
        # Second worker runs while first holds lease on PENDING refund row
        res_w2 = await worker2.recover_stale_payments()
        gateway.create_refund_release.set()
        res_w1 = await task_w1

        assert res_w1.reconciled_pending_refunds + res_w2.reconciled_pending_refunds == 1
        assert gateway.refund_calls == 1
        async with engine.connect() as conn:
            pmt_row = (
                await conn.execute(
                    text("SELECT status, amount_refunded FROM payments WHERE order_id = :oid"),
                    {"oid": oid},
                )
            ).one()
            email_cnt = await conn.scalar(
                text("SELECT count(*) FROM outbox_jobs WHERE dedupe_key = :dk"),
                {"dk": f"order_cancelled:{oid}"},
            )
        assert pmt_row[0] == "REFUNDED"
        assert pmt_row[1] == Decimal("8.00")
        assert email_cnt == 1
