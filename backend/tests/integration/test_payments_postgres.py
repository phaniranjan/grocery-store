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
        self.initiate_mode: str = "requires_payment_method"
        self.cancel_mode: str = "canceled"
        self.refund_calls = 0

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
        _ = (payment_intent_id, reason)
        self.refund_calls += 1
        return StripeRefundResult(
            stripe_refund_id=f"re_pg_{idempotency_key}",
            status="succeeded",
            amount_cents=amount_cents,
        )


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

        prods = await client.get("/api/v1/catalogue/products")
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
