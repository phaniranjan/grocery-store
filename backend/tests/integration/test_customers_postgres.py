import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.main import create_app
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
    """Upgrade schema cleanly before running PostgreSQL 16 customer integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_customer_addresses_default_uniqueness_and_gdpr_anonymization_in_postgres(
    migrated_db: Settings,
) -> None:
    app = create_app(migrated_db)

    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "gdpr-customer@example.ie",
                "password": "DublinGroceryPass123!",
                "first_name": "Roisin",
                "last_name": "Kavanagh",
                "phone": "+353871234572",
                "marketing_opt_in": True,
            },
        )
        assert reg_resp.status_code == 201
        user_id = UUID(reg_resp.json()["user"]["id"])
        access_token = reg_resp.json()["access_token"]
        refresh_token = reg_resp.json()["refresh_token"]
        headers = {"Authorization": f"Bearer {access_token}"}

        profile_resp = await client.get("/api/v1/customers/me", headers=headers)
        assert profile_resp.status_code == 200
        customer_id = UUID(profile_resp.json()["id"])

        # Create two default addresses sequentially; partial unique index stays satisfied
        addr1 = await client.post(
            "/api/v1/customers/me/addresses",
            json={
                "label": "Home",
                "line_1": "10 Baggot Street Lower",
                "city": "Dublin",
                "county": "Dublin",
                "eircode": "d02fh72",
                "is_default": True,
            },
            headers=headers,
        )
        assert addr1.status_code == 201
        assert addr1.json()["eircode"] == "D02 FH72"

        addr2 = await client.post(
            "/api/v1/customers/me/addresses",
            json={
                "label": "Office",
                "line_1": "5 Grand Canal Square",
                "city": "Dublin",
                "county": "Dublin",
                "eircode": "d02r820",
                "is_default": True,
            },
            headers=headers,
        )
        assert addr2.status_code == 201

        engine = app.state.db_engine
        async with engine.connect() as conn:
            default_count = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM customer_addresses "
                    "WHERE customer_id = :cid AND is_default = TRUE"
                ),
                {"cid": customer_id},
            )
            assert default_count == 1

        # Seed a DELIVERED historical order + active order, verify active blocks GDPR deletion
        slot_id = uuid4()
        delivered_order_id = uuid4()
        active_order_id = uuid4()
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO fulfilment_slots ("
                    "id, slot_type, slot_date, starts_at, ends_at, cutoff_at, max_orders"
                    ") VALUES ("
                    ":id, 'DELIVERY', DATE '2026-12-04', "
                    "TIMESTAMPTZ '2026-12-04T10:00:00Z', "
                    "TIMESTAMPTZ '2026-12-04T11:00:00Z', "
                    "TIMESTAMPTZ '2026-12-04T08:00:00Z', 10)"
                ),
                {"id": slot_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO orders ("
                    "id, order_number, customer_id, slot_id, fulfilment_type, status, "
                    "subtotal_incl_vat, vat_total, total_amount"
                    ") VALUES ("
                    ":id, 'ORD-GDPR-DELIVERED', :cid, :sid, 'DELIVERY', "
                    "'DELIVERED', 25.00, 2.00, 25.00)"
                ),
                {"id": delivered_order_id, "cid": customer_id, "sid": slot_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO orders ("
                    "id, order_number, customer_id, slot_id, fulfilment_type, status, "
                    "subtotal_incl_vat, vat_total, total_amount"
                    ") VALUES ("
                    ":id, 'ORD-GDPR-ACTIVE', :cid, :sid, 'DELIVERY', "
                    "'OUT_FOR_DELIVERY', 15.00, 1.00, 15.00)"
                ),
                {"id": active_order_id, "cid": customer_id, "sid": slot_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO delivery_fulfilments ("
                    "id, order_id, recipient_name, phone, line_1, line_2, city, county, "
                    "eircode, delivery_notes, status"
                    ") VALUES ("
                    ":id, :oid, 'Roisin Kavanagh', '+353871234572', "
                    "'10 Baggot Street Lower', 'Apt 2', 'Dublin', 'Dublin', "
                    "'D02 FH72', 'Leave at front door', 'DELIVERED')"
                ),
                {"id": uuid4(), "oid": delivered_order_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO device_tokens (id, user_id, platform, fcm_token) "
                    "VALUES (:id, :uid, 'IOS', 'fcm-gdpr-token-1')"
                ),
                {"id": uuid4(), "uid": user_id},
            )

        blocked_resp = await client.delete("/api/v1/customers/me", headers=headers)
        assert blocked_resp.status_code == 409
        assert blocked_resp.json()["error"]["code"] == "ACTIVE_ORDERS_EXIST"

        # Verify CONFIRMED status also blocks GDPR deletion before reaching DELIVERED
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE orders SET status = 'CONFIRMED' WHERE id = :oid"),
                {"oid": active_order_id},
            )

        confirmed_blocked_resp = await client.delete("/api/v1/customers/me", headers=headers)
        assert confirmed_blocked_resp.status_code == 409
        assert confirmed_blocked_resp.json()["error"]["code"] == "ACTIVE_ORDERS_EXIST"

        # Once active order reaches terminal DELIVERED state, GDPR deletion succeeds
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE orders SET status = 'DELIVERED' WHERE id = :oid"),
                {"oid": active_order_id},
            )

        gdpr_resp = await client.delete(
            "/api/v1/customers/me",
            headers={**headers, "X-Request-ID": "req-gdpr-pg-1"},
        )
        assert gdpr_resp.status_code == 204

        # Verify PII anonymized, addresses/devices deleted, refresh tokens revoked,
        # audit_logs written, and historical orders preserved intact.
        async with engine.connect() as conn:
            u_row = (
                await conn.execute(
                    text("SELECT email, is_active FROM users WHERE id = :uid"),
                    {"uid": user_id},
                )
            ).one()
            assert u_row.email == f"deleted_{user_id}@anonymized.local"
            assert u_row.is_active is False

            cp_row = (
                await conn.execute(
                    text(
                        "SELECT first_name, last_name, phone, marketing_opt_in, anonymized_at "
                        "FROM customer_profiles WHERE id = :cid"
                    ),
                    {"cid": customer_id},
                )
            ).one()
            assert cp_row.first_name == "[REDACTED]"
            assert cp_row.last_name == "[REDACTED]"
            assert cp_row.phone == "[REDACTED]"
            assert cp_row.marketing_opt_in is False
            assert cp_row.anonymized_at is not None

            addr_count = await conn.scalar(
                text("SELECT COUNT(*) FROM customer_addresses WHERE customer_id = :cid"),
                {"cid": customer_id},
            )
            device_count = await conn.scalar(
                text("SELECT COUNT(*) FROM device_tokens WHERE user_id = :uid"),
                {"uid": user_id},
            )
            active_rt_count = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM refresh_tokens "
                    "WHERE user_id = :uid AND revoked_at IS NULL"
                ),
                {"uid": user_id},
            )
            orders_count = await conn.scalar(
                text("SELECT COUNT(*) FROM orders WHERE customer_id = :cid"),
                {"cid": customer_id},
            )
            fulfilment_row = (
                await conn.execute(
                    text(
                        "SELECT recipient_name, phone, line_1, line_2, city, county, "
                        "eircode, delivery_notes, pii_masked_at "
                        "FROM delivery_fulfilments WHERE order_id = :oid"
                    ),
                    {"oid": delivered_order_id},
                )
            ).one()
            audit_row = (
                await conn.execute(
                    text(
                        "SELECT action, entity_type, entity_id, request_id "
                        "FROM audit_logs WHERE entity_id = :cid"
                    ),
                    {"cid": customer_id},
                )
            ).one()

            assert addr_count == 0
            assert device_count == 0
            assert active_rt_count == 0
            assert orders_count == 2
            assert fulfilment_row.recipient_name == "[REDACTED]"
            assert fulfilment_row.phone == "[REDACTED]"
            assert fulfilment_row.line_1 == "[REDACTED]"
            assert fulfilment_row.line_2 is None
            assert fulfilment_row.city == "[REDACTED]"
            assert fulfilment_row.county == "[REDACTED]"
            assert fulfilment_row.eircode == "[REDACTED]"
            assert fulfilment_row.delivery_notes is None
            assert fulfilment_row.pii_masked_at is not None
            assert audit_row.action == "CUSTOMER_GDPR_ANONYMIZED"
            assert audit_row.entity_type == "customer_profile"
            assert audit_row.request_id == "req-gdpr-pg-1"

        # Existing JWT & refresh token are immediately rejected post-anonymization
        assert (await client.get("/api/v1/customers/me", headers=headers)).status_code == 401
        assert (
            await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
        ).status_code == 401
