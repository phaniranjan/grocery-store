from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.audit.models import AuditLogModel
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.pricing_vat.models import StoreSettingsModel
from app.modules.slots.dependencies import get_slot_service
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType
from app.modules.slots.service import SlotService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()

    async def __aenter__(self) -> "_FakeUoW":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


class _MemoryState:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.users: dict[UUID, UserModel] = {}
        self.slots: dict[UUID, FulfilmentSlotModel] = {}
        self.store_settings: StoreSettingsModel | None = None
        self.audit_logs: list[AuditLogModel] = []


class _MemorySlotRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_open_slots(
        self,
        *,
        slot_type: FulfilmentType | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        now: datetime,
    ) -> list[FulfilmentSlotModel]:
        rows = [
            s
            for s in self._state.slots.values()
            if not s.is_blocked and s.cutoff_at > now and s.reserved_count < s.max_orders
        ]
        if slot_type is not None:
            rows = [s for s in rows if s.slot_type == slot_type.value]
        if from_date is not None:
            rows = [s for s in rows if s.slot_date >= from_date]
        if to_date is not None:
            rows = [s for s in rows if s.slot_date <= to_date]
        return sorted(rows, key=lambda s: (s.starts_at, s.slot_type))

    async def list_all_slots(
        self,
        *,
        slot_type: FulfilmentType | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> list[FulfilmentSlotModel]:
        rows = list(self._state.slots.values())
        if slot_type is not None:
            rows = [s for s in rows if s.slot_type == slot_type.value]
        if from_date is not None:
            rows = [s for s in rows if s.slot_date >= from_date]
        if to_date is not None:
            rows = [s for s in rows if s.slot_date <= to_date]
        return sorted(rows, key=lambda s: (s.starts_at, s.slot_type))

    async def get_slot_by_id(
        self, slot_id: UUID, *, for_update: bool = False
    ) -> FulfilmentSlotModel | None:
        _ = for_update
        return self._state.slots.get(slot_id)

    async def get_slot_by_type_and_starts(
        self, slot_type: FulfilmentType, starts_at: datetime
    ) -> FulfilmentSlotModel | None:
        for slot in self._state.slots.values():
            if slot.slot_type == slot_type.value and slot.starts_at == starts_at:
                return slot
        return None

    async def get_existing_type_starts(
        self, keys: Sequence[tuple[str, datetime]]
    ) -> set[tuple[str, datetime]]:
        key_set = set(keys)
        return {
            (s.slot_type, s.starts_at)
            for s in self._state.slots.values()
            if (s.slot_type, s.starts_at) in key_set
        }

    async def add_slot(self, slot: FulfilmentSlotModel) -> FulfilmentSlotModel:
        if slot.id is None:
            slot.id = uuid4()
        self._state.slots[slot.id] = slot
        return slot

    async def add_slots_skip_conflicts(
        self,
        slots: Sequence[FulfilmentSlotModel],
    ) -> list[FulfilmentSlotModel]:
        inserted: list[FulfilmentSlotModel] = []
        existing = {(s.slot_type, s.starts_at) for s in self._state.slots.values()}
        for slot in slots:
            key = (slot.slot_type, slot.starts_at)
            if key in existing:
                continue
            await self.add_slot(slot)
            existing.add(key)
            inserted.append(slot)
        return inserted

    async def get_store_settings(self) -> StoreSettingsModel | None:
        return self._state.store_settings

    async def add_audit_log(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _FakeAuthService:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        user = self._state.users[user_id]
        return AuthenticatedUserResponse(
            id=user.id,
            email=user.email,
            role=UserRole(user.role),
            is_active=user.is_active,
            email_verified_at=None,
            created_at=user.created_at,
        )


def _create_test_app(state: _MemoryState) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    slot_service = SlotService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        repo_factory=lambda _s: _MemorySlotRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_slot_service] = lambda: slot_service
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(state)
    return app, settings


def _auth_headers(settings: Settings, user: UserModel) -> dict[str, str]:
    token = create_access_token(
        subject=str(user.id),
        role=UserRole(user.role),
        settings=settings,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.api
async def test_slots_rbac_generation_public_queries_and_serviceability() -> None:
    now = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
    state = _MemoryState(now)
    state.store_settings = StoreSettingsModel(
        id=1,
        store_name="Dublin Grocer",
        min_order_eur=Decimal("20.00"),
        delivery_fee_eur=Decimal("5.99"),
        free_delivery_threshold_eur=Decimal("50.00"),
        collection_fee_eur=Decimal("0.00"),
        allowed_eircode_prefixes=["D01", "D02"],
    )
    manager = UserModel(
        id=uuid4(),
        email="manager@grocerystore.ie",
        password_hash="h",
        role=UserRole.STORE_MANAGER.value,
        is_active=True,
        created_at=now,
    )
    picker = UserModel(
        id=uuid4(),
        email="picker@grocerystore.ie",
        password_hash="h",
        role=UserRole.PICKER_STAFF.value,
        is_active=True,
        created_at=now,
    )
    customer = UserModel(
        id=uuid4(),
        email="shopper@grocerystore.ie",
        password_hash="h",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=now,
    )
    state.users = {u.id: u for u in (manager, picker, customer)}

    app, settings = _create_test_app(state)
    mgr_headers = _auth_headers(settings, manager)
    picker_headers = _auth_headers(settings, picker)
    cust_headers = _auth_headers(settings, customer)

    gen_payload = {
        "start_date": "2026-12-05",
        "days": 2,
        "templates": [
            {
                "slot_type": "DELIVERY",
                "start_time": "10:00:00",
                "end_time": "12:00:00",
                "cutoff_minutes_before": 120,
                "max_orders": 5,
            },
            {
                "slot_type": "COLLECTION",
                "start_time": "14:00:00",
                "end_time": "16:00:00",
                "cutoff_minutes_before": 60,
                "max_orders": 8,
            },
        ],
    }

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        assert (
            await client.post("/api/v1/admin/slots/generate", json=gen_payload)
        ).status_code == 401
        assert (
            await client.post(
                "/api/v1/admin/slots/generate", json=gen_payload, headers=cust_headers
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/admin/slots/generate", json=gen_payload, headers=picker_headers
            )
        ).status_code == 403

        gen_resp = await client.post(
            "/api/v1/admin/slots/generate",
            json=gen_payload,
            headers=mgr_headers,
        )
        assert gen_resp.status_code == 201
        assert gen_resp.json()["created_count"] == 4

        # Public listing filtered by type=DELIVERY and serviceable Eircode quote
        pub_resp = await client.get(
            "/api/v1/slots?type=DELIVERY&from=2026-12-05&to=2026-12-06&eircode=d02x285&merchandise_subtotal_incl_vat=30.00"
        )
        assert pub_resp.status_code == 200
        pub_json = pub_resp.json()
        assert pub_json["total"] == 2
        assert pub_json["quote"]["serviceable"] is True
        assert pub_json["quote"]["normalized_eircode"] == "D02 X285"
        assert pub_json["quote"]["fee_incl_vat"] == "5.99"

        # Block one delivery slot; hidden from public listing but visible to admins
        blocked_id = pub_json["items"][0]["id"]
        patch_resp = await client.patch(
            f"/api/v1/admin/slots/{blocked_id}",
            json={"is_blocked": True, "max_orders": 10},
            headers=mgr_headers,
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["is_blocked"] is True
        assert patch_resp.json()["is_open"] is False

        pub_after = await client.get("/api/v1/slots?type=DELIVERY")
        assert pub_after.status_code == 200
        assert pub_after.json()["total"] == 1

        admin_list = await client.get("/api/v1/admin/slots?type=DELIVERY", headers=mgr_headers)
        assert admin_list.status_code == 200
        assert admin_list.json()["total"] == 2

        # Ad-hoc slot conflict returns 409
        adhoc_start = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
        adhoc_payload = {
            "slot_type": "DELIVERY",
            "starts_at": adhoc_start.isoformat(),
            "ends_at": (adhoc_start + timedelta(hours=2)).isoformat(),
            "cutoff_at": (adhoc_start - timedelta(hours=1)).isoformat(),
            "max_orders": 3,
        }
        assert (
            await client.post("/api/v1/admin/slots", json=adhoc_payload, headers=mgr_headers)
        ).status_code == 201
        dup_adhoc = await client.post(
            "/api/v1/admin/slots", json=adhoc_payload, headers=mgr_headers
        )
        assert dup_adhoc.status_code == 409
        assert dup_adhoc.json()["error"]["code"] == "SLOT_CONFLICT"

        # Serviceability endpoint checks
        free_quote = await client.get(
            "/api/v1/slots/serviceability?type=DELIVERY&eircode=D01F5P2&merchandise_subtotal_incl_vat=50.00"
        )
        assert free_quote.status_code == 200
        assert free_quote.json()["free_delivery_applied"] is True
        assert free_quote.json()["fee_incl_vat"] == "0.00"

        bad_eircode = await client.get("/api/v1/slots/serviceability?type=DELIVERY&eircode=NOTANEC")
        assert bad_eircode.status_code == 422
        assert bad_eircode.json()["error"]["code"] == "INVALID_EIRCODE"

        out_area = await client.get("/api/v1/slots/serviceability?type=DELIVERY&eircode=T12C82P")
        assert out_area.status_code == 200
        assert out_area.json()["serviceable"] is False
        assert out_area.json()["reason_code"] == "EIRCODE_OUT_OF_AREA"

        coll_quote = await client.get("/api/v1/slots/serviceability?type=COLLECTION")
        assert coll_quote.status_code == 200
        assert coll_quote.json()["serviceable"] is True
        assert coll_quote.json()["fee_incl_vat"] == "0.00"
