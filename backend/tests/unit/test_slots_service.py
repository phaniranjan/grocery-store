import contextlib
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pytest
from app.core.exceptions import (
    ConflictError,
    NotFoundError,
    SlotFullError,
    ValidationDomainError,
)
from app.core.security import UserRole
from app.modules.audit.models import AuditLogModel
from app.modules.pricing_vat.models import StoreSettingsModel
from app.modules.slots.calculator import (
    _EuropeDublinFallbackTz,
    compute_slot_window_utc,
    dublin_local_to_utc,
    evaluate_serviceability_and_fees,
)
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType
from app.modules.slots.schemas import (
    SlotCreateRequest,
    SlotGenerateRequest,
    SlotTemplateInput,
    SlotUpdateRequest,
)
from app.modules.slots.service import SlotService
from pydantic import ValidationError


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False
        self.rolled_back = False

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
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _MemoryState:
    def __init__(self, now: datetime) -> None:
        self.now = now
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
            slot
            for slot in self._state.slots.values()
            if not slot.is_blocked
            and slot.cutoff_at > now
            and slot.reserved_count < slot.max_orders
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
        self,
        slot_id: UUID,
        *,
        for_update: bool = False,
    ) -> FulfilmentSlotModel | None:
        _ = for_update
        return self._state.slots.get(slot_id)

    async def get_slot_by_type_and_starts(
        self,
        slot_type: FulfilmentType,
        starts_at: datetime,
    ) -> FulfilmentSlotModel | None:
        for slot in self._state.slots.values():
            if slot.slot_type == slot_type.value and slot.starts_at == starts_at:
                return slot
        return None

    async def get_existing_type_starts(
        self,
        keys: Sequence[tuple[str, datetime]],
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


@pytest.mark.unit
def test_compute_slot_window_utc_handles_dublin_winter_and_summer_dst() -> None:
    winter_start, winter_end, winter_cutoff = compute_slot_window_utc(
        slot_date=date(2026, 12, 5),
        start_time=time(9, 0),
        end_time=time(11, 0),
        cutoff_minutes_before=90,
    )
    assert winter_start == datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    assert winter_end == datetime(2026, 12, 5, 11, 0, tzinfo=UTC)
    assert winter_cutoff == datetime(2026, 12, 5, 7, 30, tzinfo=UTC)

    # July is IST (UTC+1), so 09:00 local Dublin converts to 08:00 UTC
    summer_start, summer_end, summer_cutoff = compute_slot_window_utc(
        slot_date=date(2026, 7, 15),
        start_time=time(9, 0),
        end_time=time(11, 0),
        cutoff_minutes_before=60,
    )
    assert summer_start == datetime(2026, 7, 15, 8, 0, tzinfo=UTC)
    assert summer_end == datetime(2026, 7, 15, 10, 0, tzinfo=UTC)
    assert summer_cutoff == datetime(2026, 7, 15, 7, 0, tzinfo=UTC)


@pytest.mark.unit
def test_dublin_dst_fallback_and_transition_validation() -> None:
    fallback_tz = _EuropeDublinFallbackTz()
    tz_candidates: list[tzinfo] = [fallback_tz]
    with contextlib.suppress(ZoneInfoNotFoundError):
        tz_candidates.append(ZoneInfo("Europe/Dublin"))

    for tz in tz_candidates:
        # Spring forward Sunday 2026-03-29: 01:00 -> 02:00 IST
        assert dublin_local_to_utc(date(2026, 3, 29), time(0, 30), tz=tz) == datetime(
            2026, 3, 29, 0, 30, tzinfo=UTC
        )
        assert dublin_local_to_utc(date(2026, 3, 29), time(2, 0), tz=tz) == datetime(
            2026, 3, 29, 1, 0, tzinfo=UTC
        )
        for bad_spring in (time(1, 0), time(1, 30), time(1, 59)):
            with pytest.raises(ValidationDomainError, match="spring transition"):
                dublin_local_to_utc(date(2026, 3, 29), bad_spring, tz=tz)

        # Autumn fall back Sunday 2026-10-25: 02:00 IST -> 01:00 GMT
        assert dublin_local_to_utc(date(2026, 10, 25), time(0, 30), tz=tz) == datetime(
            2026, 10, 24, 23, 30, tzinfo=UTC
        )
        assert dublin_local_to_utc(date(2026, 10, 25), time(2, 0), tz=tz) == datetime(
            2026, 10, 25, 2, 0, tzinfo=UTC
        )
        for bad_autumn in (time(1, 0), time(1, 30), time(1, 59)):
            with pytest.raises(ValidationDomainError, match="autumn transition"):
                dublin_local_to_utc(date(2026, 10, 25), bad_autumn, tz=tz)

        # Verify fold=0 vs fold=1 and fromutc() on autumn overlap
        utc_first_0130 = datetime(2026, 10, 25, 0, 30, tzinfo=UTC).astimezone(tz)
        utc_second_0130 = datetime(2026, 10, 25, 1, 30, tzinfo=UTC).astimezone(tz)
        assert (utc_first_0130.hour, utc_first_0130.minute, utc_first_0130.fold) == (1, 30, 0)
        assert (utc_second_0130.hour, utc_second_0130.minute, utc_second_0130.fold) == (1, 30, 1)
        assert utc_first_0130.utcoffset() == timedelta(hours=1)
        assert utc_second_0130.utcoffset() == timedelta(0)
        assert utc_first_0130.tzname() == "IST"
        assert utc_second_0130.tzname() == "GMT"


@pytest.mark.unit
def test_eircode_serviceability_and_fee_quotes_delivery_vs_collection() -> None:
    settings = StoreSettingsModel(
        id=1,
        store_name="Dublin Grocer",
        min_order_eur=Decimal("25.00"),
        delivery_fee_eur=Decimal("5.99"),
        free_delivery_threshold_eur=Decimal("60.00"),
        collection_fee_eur=Decimal("1.50"),
        allowed_eircode_prefixes=["D01", "D02", "D6W"],
        tax_config_confirmed=True,
    )

    ok_quote = evaluate_serviceability_and_fees(
        slot_type=FulfilmentType.DELIVERY,
        settings=settings,
        eircode="d02 x285",
        merchandise_subtotal_incl_vat=Decimal("40.00"),
    )
    assert ok_quote.serviceable is True
    assert ok_quote.normalized_eircode == "D02 X285"
    assert ok_quote.matched_prefix == "D02"
    assert ok_quote.fee_incl_vat == Decimal("5.99")
    assert ok_quote.meets_min_order is True
    assert ok_quote.free_delivery_applied is False

    # Free delivery threshold reached
    free_quote = evaluate_serviceability_and_fees(
        slot_type=FulfilmentType.DELIVERY,
        settings=settings,
        eircode="D6W R234",
        merchandise_subtotal_incl_vat=Decimal("60.00"),
    )
    assert free_quote.serviceable is True
    assert free_quote.matched_prefix == "D6W"
    assert free_quote.fee_incl_vat == Decimal("0.00")
    assert free_quote.free_delivery_applied is True

    # Out of service area
    out_of_area = evaluate_serviceability_and_fees(
        slot_type=FulfilmentType.DELIVERY,
        settings=settings,
        eircode="T12 C82P",
        merchandise_subtotal_incl_vat=Decimal("30.00"),
    )
    assert out_of_area.serviceable is False
    assert out_of_area.reason_code == "EIRCODE_OUT_OF_AREA"

    # Collection ignores delivery coverage & uses collection_fee_eur
    collection_quote = evaluate_serviceability_and_fees(
        slot_type=FulfilmentType.COLLECTION,
        settings=settings,
        eircode=None,
        merchandise_subtotal_incl_vat=Decimal("20.00"),
    )
    assert collection_quote.serviceable is True
    assert collection_quote.fee_incl_vat == Decimal("1.50")
    assert collection_quote.meets_min_order is False
    assert collection_quote.free_delivery_applied is False

    # Unconfigured delivery prefixes
    no_coverage = StoreSettingsModel(
        id=1,
        store_name="Dublin Grocer",
        min_order_eur=Decimal("0.00"),
        delivery_fee_eur=Decimal("4.99"),
        collection_fee_eur=Decimal("0.00"),
        allowed_eircode_prefixes=[],
    )
    unconfigured = evaluate_serviceability_and_fees(
        slot_type=FulfilmentType.DELIVERY,
        settings=no_coverage,
        eircode="D02 X285",
    )
    assert unconfigured.serviceable is False
    assert unconfigured.reason_code == "DELIVERY_COVERAGE_UNCONFIGURED"

    with pytest.raises(ValidationDomainError, match="Invalid Irish Eircode"):
        evaluate_serviceability_and_fees(
            slot_type=FulfilmentType.DELIVERY,
            settings=settings,
            eircode="BADCODE",
        )


@pytest.mark.unit
def test_slot_schemas_reject_invalid_windows() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    with pytest.raises(ValidationError, match="ends_at"):
        SlotCreateRequest(
            slot_type=FulfilmentType.DELIVERY,
            starts_at=now + timedelta(hours=4),
            ends_at=now + timedelta(hours=3),
            cutoff_at=now + timedelta(hours=2),
            max_orders=5,
        )

    with pytest.raises(ValidationError, match="cutoff_at"):
        SlotCreateRequest(
            slot_type=FulfilmentType.DELIVERY,
            starts_at=now + timedelta(hours=2),
            ends_at=now + timedelta(hours=4),
            cutoff_at=now + timedelta(hours=3),
            max_orders=5,
        )

    with pytest.raises(ValidationError, match="days_of_week"):
        SlotTemplateInput(
            slot_type=FulfilmentType.COLLECTION,
            days_of_week=[],
            start_time=time(10, 0),
            end_time=time(12, 0),
            max_orders=4,
        )


@pytest.mark.unit
async def test_slot_generation_cutoff_blocking_and_capacity_lifecycle() -> None:
    now = datetime(2026, 12, 4, 7, 0, tzinfo=UTC)
    state = _MemoryState(now)
    service = SlotService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        repo_factory=lambda _s: _MemorySlotRepo(state),
        now_fn=lambda: state.now,
    )

    # Generate slots across 2 days (Mon/Fri/Sat filter: Dec 4 is Friday=4, Dec 5 is Saturday=5)
    generated = await service.generate_slots(
        SlotGenerateRequest(
            start_date=date(2026, 12, 4),
            days=2,
            templates=[
                SlotTemplateInput(
                    slot_type=FulfilmentType.DELIVERY,
                    days_of_week=[4, 5],
                    start_time=time(10, 0),
                    end_time=time(12, 0),
                    cutoff_minutes_before=120,
                    max_orders=2,
                ),
                SlotTemplateInput(
                    slot_type=FulfilmentType.COLLECTION,
                    days_of_week=[5],
                    start_time=time(14, 0),
                    end_time=time(16, 0),
                    cutoff_minutes_before=60,
                    max_orders=1,
                ),
            ],
        ),
        actor_user_id=uuid4(),
        actor_role=UserRole.STORE_MANAGER,
        ip_address="192.0.2.50",
        request_id="req-gen",
    )
    assert generated.created_count == 3
    assert generated.skipped_count == 0
    assert len(state.audit_logs) == 3

    # Re-running with skip_existing=True skips all 3 without conflict
    rerun = await service.generate_slots(
        SlotGenerateRequest(
            start_date=date(2026, 12, 4),
            days=2,
            skip_existing=True,
            templates=[
                SlotTemplateInput(
                    slot_type=FulfilmentType.DELIVERY,
                    days_of_week=[4, 5],
                    start_time=time(10, 0),
                    end_time=time(12, 0),
                    cutoff_minutes_before=120,
                    max_orders=2,
                ),
            ],
        ),
        actor_user_id=uuid4(),
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id=None,
    )
    assert rerun.created_count == 0
    assert rerun.skipped_count == 2

    dec4_delivery = next(s for s in generated.items if s.slot_date == date(2026, 12, 4))
    # cutoff_at is 08:00 UTC; at 07:00 UTC slot is open and accepts 2 reservations
    r1 = await service.reserve_slot(dec4_delivery.id, expected_slot_type=FulfilmentType.DELIVERY)
    assert r1.reserved_count == 1
    assert r1.remaining_capacity == 1

    # Wrong slot_type rejected
    with pytest.raises(ValidationDomainError, match="DELIVERY"):
        await service.reserve_slot(dec4_delivery.id, expected_slot_type=FulfilmentType.COLLECTION)

    r2 = await service.reserve_slot(dec4_delivery.id)
    assert r2.reserved_count == 2
    assert r2.is_open is False

    with pytest.raises(SlotFullError, match="capacity"):
        await service.reserve_slot(dec4_delivery.id)

    with pytest.raises(ConflictError, match="reserved_count"):
        await service.update_slot(
            dec4_delivery.id,
            SlotUpdateRequest(max_orders=1),
            actor_user_id=uuid4(),
            actor_role=UserRole.ADMIN,
            ip_address=None,
            request_id=None,
        )

    # Release 1 unit -> slot opens again; then advance clock past cutoff -> blocked by cutoff
    released = await service.release_slot(dec4_delivery.id)
    assert released.reserved_count == 1
    assert released.is_open is True

    state.now = datetime(2026, 12, 4, 8, 0, tzinfo=UTC)
    with pytest.raises(ValidationDomainError, match="cutoff"):
        await service.reserve_slot(dec4_delivery.id)

    with pytest.raises(NotFoundError, match="not found"):
        await service.reserve_slot(uuid4())
