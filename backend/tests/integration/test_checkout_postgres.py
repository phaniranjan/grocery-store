import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import ExternalServiceUnavailableError, InsufficientStockError
from app.core.security import PasswordHasher, UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.main import create_app
from app.modules.checkout.dependencies import get_payment_gateway
from app.modules.checkout.gateway import PaymentInitiationResult
from app.modules.checkout.schemas import CheckoutConfirmRequest
from app.modules.checkout.service import CheckoutService
from app.modules.payments.models import PaymentStatus
from app.modules.slots.models import FulfilmentType
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run_alembic(*args: str) -> None:
    alembic_exe = Path(sys.executable).with_name("alembic")
    cmd = (
        [str(alembic_exe), *args]
        if alembic_exe.exists()
        else [sys.executable, "-m", "alembic", *args]
    )
    subprocess.run(cmd, cwd=BACKEND_ROOT, check=True, capture_output=True, text=True)


@pytest.fixture
async def migrated_db() -> AsyncIterator[Settings]:
    """Reset and upgrade PostgreSQL 16 schema cleanly for checkout integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


class _SwitchableGateway:
    def __init__(self, *, fail_uncertain: bool = False) -> None:
        self.fail_uncertain = fail_uncertain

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
        _ = (order_number, amount_eur, amount_cents, currency, idempotency_key)
        if self.fail_uncertain:
            raise ExternalServiceUnavailableError(
                "Payment gateway status uncertain.",
                code="PAYMENT_STATUS_UNCERTAIN",
            )
        return PaymentInitiationResult(
            payment_intent_id=f"pi_pg_{order_id}",
            client_secret=f"pi_pg_{order_id}_secret",
            payment_status=PaymentStatus.REQUIRES_PAYMENT,
        )


@pytest.mark.integration
async def test_checkout_tx1_lock_order_idempotency_uncertainty_and_stock_concurrency_in_postgres(
    migrated_db: Settings,
) -> None:
    app = create_app(migrated_db)
    gateway = _SwitchableGateway()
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
        zero_tax_id = uuid4()
        std_tax_id = uuid4()
        pw_hash = PasswordHasher().hash_password("ManagerCheckout123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'mgr-checkout@grocerystore.ie', :pw, :role, TRUE)"
                ),
                {"id": manager_id, "pw": pw_hash, "role": UserRole.STORE_MANAGER.value},
            )
            await conn.execute(
                text(
                    "INSERT INTO tax_categories (id, code, name, rate, is_active) VALUES "
                    "(:z_id, 'ZERO_0', 'Zero Food', 0.0000, TRUE), "
                    "(:s_id, 'STANDARD_23', 'Standard 23%', 0.2300, TRUE)"
                ),
                {"z_id": zero_tax_id, "s_id": std_tax_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, min_order_eur, delivery_fee_eur, collection_fee_eur, "
                    "delivery_vat_mode, vat_rounding_mode, tax_config_confirmed, "
                    "allowed_eircode_prefixes) "
                    "VALUES (1, 'Dublin Grocer', 10.00, 5.99, 0.00, 'STANDARD_23', 'LINE_LEVEL', "
                    "TRUE, ARRAY['D02']) "
                    "ON CONFLICT (id) DO UPDATE SET "
                    "min_order_eur = 10.00, delivery_fee_eur = 5.99, collection_fee_eur = 0.00, "
                    "delivery_vat_mode = 'STANDARD_23', vat_rounding_mode = 'LINE_LEVEL', "
                    "tax_config_confirmed = TRUE, allowed_eircode_prefixes = ARRAY['D02']"
                )
            )

        mgr_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "mgr-checkout@grocerystore.ie", "password": "ManagerCheckout123!"},
        )
        assert mgr_login.status_code == 200
        mgr_headers = {"Authorization": f"Bearer {mgr_login.json()['access_token']}"}

        cat_resp = await client.post(
            "/api/v1/admin/categories",
            json={"name": "Checkout Goods"},
            headers=mgr_headers,
        )
        assert cat_resp.status_code == 201
        cat_id = cat_resp.json()["id"]

        prod_a_resp = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": cat_id,
                "tax_category_id": str(std_tax_id),
                "sku": "CHK-A",
                "name": "Sparkling Water",
                "pricing_unit": "UNIT",
                "unit_display_label": "6-pack",
                "unit_price_incl_vat": "10.00",
                "deposit_amount_eur": "0.90",
                "initial_stock_qty": "10",
            },
            headers=mgr_headers,
        )
        assert prod_a_resp.status_code == 201
        prod_a = UUID(prod_a_resp.json()["id"])

        prod_b_resp = await client.post(
            "/api/v1/admin/products",
            json={
                "category_id": cat_id,
                "tax_category_id": str(zero_tax_id),
                "sku": "CHK-B",
                "name": "Farmhouse Bread",
                "pricing_unit": "UNIT",
                "unit_display_label": "800g",
                "unit_price_incl_vat": "5.00",
                "deposit_amount_eur": "0.00",
                "initial_stock_qty": "10",
            },
            headers=mgr_headers,
        )
        assert prod_b_resp.status_code == 201
        prod_b = UUID(prod_b_resp.json()["id"])

        promo_resp = await client.post(
            "/api/v1/admin/promotions",
            json={
                "code": "CHK3",
                "discount_type": "FIXED_AMOUNT",
                "discount_value": "3.00",
                "min_order_eur": "15.00",
                "max_uses_per_customer": 2,
                "starts_at": (now - timedelta(hours=1)).isoformat(),
                "ends_at": (now + timedelta(days=5)).isoformat(),
            },
            headers=mgr_headers,
        )
        assert promo_resp.status_code == 201

        slot_resp = await client.post(
            "/api/v1/admin/slots",
            json={
                "slot_type": "DELIVERY",
                "slot_date": (date.today() + timedelta(days=2)).isoformat(),
                "starts_at": (now + timedelta(days=2)).isoformat(),
                "ends_at": (now + timedelta(days=2, hours=2)).isoformat(),
                "cutoff_at": (now + timedelta(days=2) - timedelta(hours=2)).isoformat(),
                "max_orders": 10,
            },
            headers=mgr_headers,
        )
        assert slot_resp.status_code == 201
        slot_id = UUID(slot_resp.json()["id"])

        coll_slot_resp = await client.post(
            "/api/v1/admin/slots",
            json={
                "slot_type": "COLLECTION",
                "slot_date": (date.today() + timedelta(days=2)).isoformat(),
                "starts_at": (now + timedelta(days=2, hours=3)).isoformat(),
                "ends_at": (now + timedelta(days=2, hours=5)).isoformat(),
                "cutoff_at": (now + timedelta(days=2, hours=1)).isoformat(),
                "max_orders": 10,
            },
            headers=mgr_headers,
        )
        assert coll_slot_resp.status_code == 201
        coll_slot_id = UUID(coll_slot_resp.json()["id"])

        # Register 1st customer, save Eircode, fill cart, confirm with uncertainty -> recover
        reg1 = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "chk-buyer1@example.ie",
                "password": "BuyerPass123!",
                "first_name": "Siobhan",
                "last_name": "OConnor",
                "phone": "+353871234001",
            },
        )
        assert reg1.status_code == 201
        c1_headers = {"Authorization": f"Bearer {reg1.json()['access_token']}"}

        addr1_resp = await client.post(
            "/api/v1/customers/me/addresses",
            json={
                "label": "Home",
                "line_1": "20 Merrion Square",
                "city": "Dublin",
                "county": "Dublin",
                "eircode": "D02 X285",
                "is_default": True,
            },
            headers=c1_headers,
        )
        assert addr1_resp.status_code == 201
        addr1_id = addr1_resp.json()["id"]

        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(prod_a), "quantity": "1"},
                headers=c1_headers,
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/cart/items",
                json={"product_id": str(prod_b), "quantity": "1"},
                headers=c1_headers,
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/cart/promo",
                json={"code": "CHK3"},
                headers=c1_headers,
            )
        ).status_code == 200

        confirm_payload = {
            "fulfilment_type": "DELIVERY",
            "slot_id": str(slot_id),
            "address_id": addr1_id,
        }

        # Uncertain Phase B preserves holds -> 503 PAYMENT_STATUS_UNCERTAIN
        gateway.fail_uncertain = True
        uncertain = await client.post(
            "/api/v1/checkout/confirm",
            json=confirm_payload,
            headers={**c1_headers, "Idempotency-Key": "pg-idem-1"},
        )
        assert uncertain.status_code == 503
        assert uncertain.json()["error"]["code"] == "PAYMENT_STATUS_UNCERTAIN"
        pending_order_id = UUID(uncertain.json()["error"]["details"][0]["order_id"])

        async with engine.connect() as conn:
            inv_rows = (
                await conn.execute(
                    text(
                        "SELECT product_id, reserved_qty FROM inventory_items "
                        "WHERE product_id IN (:pa, :pb)"
                    ),
                    {"pa": prod_a, "pb": prod_b},
                )
            ).all()
            assert all(r.reserved_qty == Decimal("1.000") for r in inv_rows)

        # Retry same Idempotency-Key when gateway stabilizes -> completes Tx2 cleanly
        gateway.fail_uncertain = False
        recovered = await client.post(
            "/api/v1/checkout/confirm",
            json=confirm_payload,
            headers={**c1_headers, "Idempotency-Key": "pg-idem-1"},
        )
        assert recovered.status_code == 201
        rec_json = recovered.json()
        assert UUID(rec_json["order_id"]) == pending_order_id
        assert rec_json["discount_amount"] == "3.00"
        assert rec_json["total_amount"] == "18.89"  # (15.00 - 3.00) + 5.99 + 0.90

        # Replay returns cached 201 with single reservation count
        replay = await client.post(
            "/api/v1/checkout/confirm",
            json=confirm_payload,
            headers={**c1_headers, "Idempotency-Key": "pg-idem-1"},
        )
        assert replay.status_code == 201
        assert replay.json() == rec_json

        # Reversed-basket concurrency (A,B vs B,A) + last-stock race on remaining 9 units:
        # 5 buyers each request 2 units of prod_a (9 available -> 4 succeed, 0 deadlocks).
        buyer_tokens: list[tuple[UUID, str]] = []
        for idx in range(5):
            r = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": f"race-buyer-{idx}@example.ie",
                    "password": "RaceBuyerPass123!",
                    "first_name": "Race",
                    "last_name": f"Buyer{idx}",
                    "phone": f"+35387123410{idx}",
                },
            )
            assert r.status_code == 201
            tok = r.json()["access_token"]
            hdr = {"Authorization": f"Bearer {tok}"}
            me = await client.get("/api/v1/customers/me", headers=hdr)
            uid = UUID(me.json()["user_id"])
            # Alternate add order (A then B vs B then A) to stress global lock ordering
            first, second = (prod_a, prod_b) if idx % 2 == 0 else (prod_b, prod_a)
            assert (
                await client.post(
                    "/api/v1/cart/items",
                    json={"product_id": str(first), "quantity": "2" if first == prod_a else "1"},
                    headers=hdr,
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/cart/items",
                    json={"product_id": str(second), "quantity": "2" if second == prod_a else "1"},
                    headers=hdr,
                )
            ).status_code == 200
            buyer_tokens.append((uid, tok))

        barrier = asyncio.Barrier(len(buyer_tokens))
        checkout_svc = CheckoutService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            payment_gateway=gateway,
        )

        async def _race_checkout(uid: UUID, idx: int) -> str:
            await barrier.wait()
            try:
                await checkout_svc.confirm_checkout(
                    uid,
                    CheckoutConfirmRequest(
                        fulfilment_type=FulfilmentType.COLLECTION,
                        slot_id=coll_slot_id,
                    ),
                    idempotency_key=f"race-key-{idx}",
                )
            except InsufficientStockError:
                return "INSUFFICIENT_STOCK"
            return "CONFIRMED_HOLD"

        raw_outcomes = await asyncio.gather(
            *[_race_checkout(uid, i) for i, (uid, _tok) in enumerate(buyer_tokens)],
            return_exceptions=True,
        )
        unexpected_errors = [item for item in raw_outcomes if isinstance(item, BaseException)]
        assert not unexpected_errors, (
            f"Unexpected concurrent checkout errors: {unexpected_errors!r}"
        )
        # 9 available for prod_a / 2 per buyer -> 4 succeed (8 units), 1 fails INSUFFICIENT_STOCK
        assert raw_outcomes.count("CONFIRMED_HOLD") == 4
        assert raw_outcomes.count("INSUFFICIENT_STOCK") == 1

        async with engine.connect() as conn:
            prod_a_inv = (
                await conn.execute(
                    text(
                        "SELECT on_hand_qty, reserved_qty FROM inventory_items "
                        "WHERE product_id = :pid"
                    ),
                    {"pid": prod_a},
                )
            ).one()
            # 1 from pg-idem-1 + 4*2 from concurrent COLLECTION race = 9.000 <= 10.000
            assert prod_a_inv.reserved_qty == Decimal("9.000")
            assert prod_a_inv.reserved_qty <= prod_a_inv.on_hand_qty
