import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import SlotFullError
from app.core.security import PasswordHasher, UserRole
from app.core.uow import SqlAlchemyUnitOfWork
from app.main import create_app
from app.modules.slots.models import FulfilmentType
from app.modules.slots.repository import SqlAlchemySlotRepository
from app.modules.slots.service import SlotService
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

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
    """Reset and upgrade PostgreSQL 16 schema cleanly for slot integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_slots_generation_serviceability_and_concurrent_booking_in_postgres(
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
        engine = app.state.db_engine
        session_factory = app.state.session_factory
        manager_id = uuid4()
        pw_hash = PasswordHasher().hash_password("ManagerSlotPass123!")

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, role, is_active) "
                    "VALUES (:id, 'manager-slot@grocerystore.ie', :pw, :role, TRUE)"
                ),
                {"id": manager_id, "pw": pw_hash, "role": UserRole.STORE_MANAGER.value},
            )
            await conn.execute(
                text(
                    "INSERT INTO store_settings "
                    "(id, store_name, min_order_eur, delivery_fee_eur, "
                    "free_delivery_threshold_eur, collection_fee_eur, allowed_eircode_prefixes) "
                    "VALUES (1, 'Dublin Grocer', 20.00, 5.99, 50.00, 1.00, ARRAY['D01', 'D02']) "
                    "ON CONFLICT (id) DO UPDATE SET "
                    "min_order_eur = 20.00, delivery_fee_eur = 5.99, "
                    "free_delivery_threshold_eur = 50.00, collection_fee_eur = 1.00, "
                    "allowed_eircode_prefixes = ARRAY['D01', 'D02']"
                )
            )

        mgr_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "manager-slot@grocerystore.ie", "password": "ManagerSlotPass123!"},
        )
        assert mgr_login.status_code == 200
        mgr_headers = {"Authorization": f"Bearer {mgr_login.json()['access_token']}"}

        tomorrow = date.today() + timedelta(days=1)
        gen_resp = await client.post(
            "/api/v1/admin/slots/generate",
            json={
                "start_date": tomorrow.isoformat(),
                "days": 2,
                "templates": [
                    {
                        "slot_type": "DELIVERY",
                        "start_time": "10:00:00",
                        "end_time": "12:00:00",
                        "cutoff_minutes_before": 60,
                        "max_orders": 2,
                    },
                    {
                        "slot_type": "COLLECTION",
                        "start_time": "14:00:00",
                        "end_time": "16:00:00",
                        "cutoff_minutes_before": 30,
                        "max_orders": 2,
                    },
                ],
            },
            headers=mgr_headers,
        )
        assert gen_resp.status_code == 201
        assert gen_resp.json()["created_count"] == 4

        # Check delivery serviceability and free-threshold quote via HTTP
        svc_ok = await client.get(
            "/api/v1/slots/serviceability?type=DELIVERY&eircode=D02X285&merchandise_subtotal_incl_vat=35.00"
        )
        assert svc_ok.status_code == 200
        assert svc_ok.json()["serviceable"] is True
        assert svc_ok.json()["fee_incl_vat"] == "5.99"

        svc_coll = await client.get("/api/v1/slots/serviceability?type=COLLECTION")
        assert svc_coll.status_code == 200
        assert svc_coll.json()["serviceable"] is True
        assert svc_coll.json()["fee_incl_vat"] == "1.00"

        # Create a dedicated future ad-hoc slot with max_orders=2 to race 8 concurrent bookers
        future_start = datetime.now(UTC) + timedelta(days=3)
        adhoc_resp = await client.post(
            "/api/v1/admin/slots",
            json={
                "slot_type": "DELIVERY",
                "starts_at": future_start.isoformat(),
                "ends_at": (future_start + timedelta(hours=2)).isoformat(),
                "cutoff_at": (future_start - timedelta(hours=2)).isoformat(),
                "max_orders": 2,
            },
            headers=mgr_headers,
        )
        assert adhoc_resp.status_code == 201
        contended_slot_id = UUID(adhoc_resp.json()["id"])

        # Concurrent PostgreSQL booking race with FOR UPDATE row locking
        total_contenders = 8
        barrier = asyncio.Barrier(total_contenders)
        slot_service = SlotService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            repo_factory=SqlAlchemySlotRepository,
        )

        async def _attempt_booking() -> str:
            await barrier.wait()
            try:
                await slot_service.reserve_slot(
                    contended_slot_id,
                    expected_slot_type=FulfilmentType.DELIVERY,
                )
            except SlotFullError:
                return "SLOT_FULL"
            return "BOOKED"

        outcomes = await asyncio.gather(*[_attempt_booking() for _ in range(total_contenders)])
        assert outcomes.count("BOOKED") == 2
        assert outcomes.count("SLOT_FULL") == total_contenders - 2

        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT reserved_count, max_orders FROM fulfilment_slots WHERE id = :sid"),
                    {"sid": contended_slot_id},
                )
            ).one()
            assert row.reserved_count == 2
            assert row.max_orders == 2
            assert row.reserved_count <= row.max_orders

        # Releasing 1 unit allows 1 subsequent booking while another fails SlotFullError
        released = await slot_service.release_slot(contended_slot_id)
        assert released.reserved_count == 1

        race_two_barrier = asyncio.Barrier(3)

        async def _race_last_spot() -> str:
            await race_two_barrier.wait()
            try:
                await slot_service.reserve_slot(contended_slot_id)
            except SlotFullError:
                return "SLOT_FULL"
            return "BOOKED"

        second_race = await asyncio.gather(*[_race_last_spot() for _ in range(3)])
        assert second_race.count("BOOKED") == 1
        assert second_race.count("SLOT_FULL") == 2

        # Direct DB check constraint rejects reserved_count > max_orders even outside ORM
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "UPDATE fulfilment_slots "
                        "SET reserved_count = max_orders + 1 WHERE id = :sid"
                    ),
                    {"sid": contended_slot_id},
                )

        # Concurrent generate_slots(skip_existing=True) cleanly skips colliding slots
        gen_race_barrier = asyncio.Barrier(2)
        gen_race_date = tomorrow + timedelta(days=10)
        gen_race_payload = {
            "start_date": gen_race_date.isoformat(),
            "days": 2,
            "skip_existing": True,
            "templates": [
                {
                    "slot_type": "DELIVERY",
                    "start_time": "16:00:00",
                    "end_time": "18:00:00",
                    "cutoff_minutes_before": 60,
                    "max_orders": 4,
                }
            ],
        }

        async def _generate_race() -> dict[str, int]:
            await gen_race_barrier.wait()
            resp = await client.post(
                "/api/v1/admin/slots/generate",
                json=gen_race_payload,
                headers=mgr_headers,
            )
            assert resp.status_code == 201
            data = resp.json()
            return {"created": data["created_count"], "skipped": data["skipped_count"]}

        gen_results = await asyncio.gather(_generate_race(), _generate_race())
        assert sum(r["created"] for r in gen_results) == 2
        assert sum(r["skipped"] for r in gen_results) == 2

        # Audit log integrity check
        async with engine.connect() as conn:
            created_audits = (
                await conn.execute(
                    text(
                        "SELECT COUNT(*) FROM audit_logs "
                        "WHERE entity_type = 'fulfilment_slot' AND action = 'SLOT_CREATED'"
                    )
                )
            ).scalar_one()
            assert created_audits == 7
