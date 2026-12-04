from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.money import ZERO_EUR
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.service import normalize_ip_for_inet
from app.modules.slots.calculator import (
    STORE_TIMEZONE,
    assert_slot_bookable,
    compute_slot_window_utc,
    ensure_utc,
    evaluate_serviceability_and_fees,
    slot_unavailability_reason,
)
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType
from app.modules.slots.repository import SlotRepository, SqlAlchemySlotRepository
from app.modules.slots.schemas import (
    AdminSlotListResponse,
    FulfilmentQuoteResponse,
    PublicSlotListResponse,
    SlotCreateRequest,
    SlotGenerateRequest,
    SlotGenerateResponse,
    SlotResponse,
    SlotUpdateRequest,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _to_slot_response(slot: FulfilmentSlotModel, *, now: datetime) -> SlotResponse:
    remaining = max(0, slot.max_orders - slot.reserved_count)
    is_open = slot_unavailability_reason(slot, now=now) is None
    return SlotResponse(
        id=slot.id,
        slot_type=FulfilmentType(slot.slot_type),
        slot_date=slot.slot_date,
        starts_at=ensure_utc(slot.starts_at),
        ends_at=ensure_utc(slot.ends_at),
        cutoff_at=ensure_utc(slot.cutoff_at),
        max_orders=slot.max_orders,
        reserved_count=slot.reserved_count,
        remaining_capacity=remaining,
        is_blocked=slot.is_blocked,
        is_open=is_open,
    )


def _slot_audit_snapshot(slot: FulfilmentSlotModel) -> dict[str, Any]:
    return {
        "id": str(slot.id),
        "slot_type": slot.slot_type,
        "slot_date": slot.slot_date.isoformat(),
        "starts_at": ensure_utc(slot.starts_at).isoformat(),
        "ends_at": ensure_utc(slot.ends_at).isoformat(),
        "cutoff_at": ensure_utc(slot.cutoff_at).isoformat(),
        "max_orders": slot.max_orders,
        "reserved_count": slot.reserved_count,
        "is_blocked": slot.is_blocked,
    }


async def reserve_slot_in_repo(
    repo: SlotRepository,
    *,
    slot_id: UUID,
    now: datetime,
    expected_slot_type: FulfilmentType | None = None,
) -> FulfilmentSlotModel:
    """Lock a slot FOR UPDATE, enforce cutoff/block/capacity, and increment reserved_count.

    Designed for direct use inside higher-level checkout transactions (`Order` ->
    `FulfilmentSlot` -> `InventoryItem` -> `StockReservation`) as well as standalone tests.
    """
    slot = await repo.get_slot_by_id(slot_id, for_update=True)
    if slot is None:
        raise NotFoundError("Fulfilment slot not found.", code="SLOT_NOT_FOUND")
    assert_slot_bookable(slot, now=now, expected_slot_type=expected_slot_type)
    slot.reserved_count += 1
    return slot


async def release_slot_in_repo(
    repo: SlotRepository,
    *,
    slot_id: UUID,
) -> FulfilmentSlotModel:
    """Lock a slot FOR UPDATE and decrement reserved_count safely."""
    slot = await repo.get_slot_by_id(slot_id, for_update=True)
    if slot is None:
        raise NotFoundError("Fulfilment slot not found.", code="SLOT_NOT_FOUND")
    if slot.reserved_count <= 0:
        raise ConflictError(
            "Fulfilment slot has no reserved capacity to release.",
            code="SLOT_NO_RESERVATIONS",
        )
    slot.reserved_count -= 1
    return slot


class SlotService:
    """Application service for delivery/collection slots, Eircode coverage, and capacity locks."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        repo_factory: Callable[[AsyncSession], SlotRepository] = SqlAlchemySlotRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def list_open_slots(
        self,
        *,
        slot_type: FulfilmentType | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        eircode: str | None = None,
        merchandise_subtotal_incl_vat: Decimal = ZERO_EUR,
    ) -> PublicSlotListResponse:
        if from_date is not None and to_date is not None and to_date < from_date:
            raise ValidationDomainError(
                "to_date cannot be earlier than from_date.",
                code="INVALID_DATE_RANGE",
            )
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows = await repo.list_open_slots(
                slot_type=slot_type,
                from_date=from_date,
                to_date=to_date,
                now=now,
            )
            open_rows = [row for row in rows if slot_unavailability_reason(row, now=now) is None]
            items = [_to_slot_response(row, now=now) for row in open_rows]

            quote: FulfilmentQuoteResponse | None = None
            if slot_type is not None or (eircode is not None and eircode.strip()):
                settings = await repo.get_store_settings()
                quote_result = evaluate_serviceability_and_fees(
                    slot_type=slot_type or FulfilmentType.DELIVERY,
                    settings=settings,
                    eircode=eircode,
                    merchandise_subtotal_incl_vat=merchandise_subtotal_incl_vat,
                )
                quote = FulfilmentQuoteResponse(
                    slot_type=quote_result.slot_type,
                    serviceable=quote_result.serviceable,
                    reason_code=quote_result.reason_code,
                    message=quote_result.message,
                    normalized_eircode=quote_result.normalized_eircode,
                    matched_prefix=quote_result.matched_prefix,
                    merchandise_subtotal_incl_vat=quote_result.merchandise_subtotal_incl_vat,
                    fee_incl_vat=quote_result.fee_incl_vat,
                    min_order_eur=quote_result.min_order_eur,
                    meets_min_order=quote_result.meets_min_order,
                    free_delivery_threshold_eur=quote_result.free_delivery_threshold_eur,
                    free_delivery_applied=quote_result.free_delivery_applied,
                )

            return PublicSlotListResponse(items=items, total=len(items), quote=quote)

    async def check_serviceability(
        self,
        *,
        slot_type: FulfilmentType,
        eircode: str | None = None,
        merchandise_subtotal_incl_vat: Decimal = ZERO_EUR,
    ) -> FulfilmentQuoteResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            settings = await repo.get_store_settings()
            quote_result = evaluate_serviceability_and_fees(
                slot_type=slot_type,
                settings=settings,
                eircode=eircode,
                merchandise_subtotal_incl_vat=merchandise_subtotal_incl_vat,
            )
            return FulfilmentQuoteResponse(
                slot_type=quote_result.slot_type,
                serviceable=quote_result.serviceable,
                reason_code=quote_result.reason_code,
                message=quote_result.message,
                normalized_eircode=quote_result.normalized_eircode,
                matched_prefix=quote_result.matched_prefix,
                merchandise_subtotal_incl_vat=quote_result.merchandise_subtotal_incl_vat,
                fee_incl_vat=quote_result.fee_incl_vat,
                min_order_eur=quote_result.min_order_eur,
                meets_min_order=quote_result.meets_min_order,
                free_delivery_threshold_eur=quote_result.free_delivery_threshold_eur,
                free_delivery_applied=quote_result.free_delivery_applied,
            )

    async def list_admin_slots(
        self,
        *,
        slot_type: FulfilmentType | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> AdminSlotListResponse:
        if from_date is not None and to_date is not None and to_date < from_date:
            raise ValidationDomainError(
                "to_date cannot be earlier than from_date.",
                code="INVALID_DATE_RANGE",
            )
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows = await repo.list_all_slots(
                slot_type=slot_type,
                from_date=from_date,
                to_date=to_date,
            )
            items = [_to_slot_response(row, now=now) for row in rows]
            return AdminSlotListResponse(items=items, total=len(items))

    async def create_slot(
        self,
        payload: SlotCreateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> SlotResponse:
        now = self._now_fn()
        slot_date = payload.slot_date or payload.starts_at.astimezone(STORE_TIMEZONE).date()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            existing = await repo.get_slot_by_type_and_starts(payload.slot_type, payload.starts_at)
            if existing is not None:
                raise ConflictError(
                    "A fulfilment slot already exists for this slot_type and starts_at.",
                    code="SLOT_CONFLICT",
                )

            slot = FulfilmentSlotModel(
                id=uuid4(),
                slot_type=payload.slot_type.value,
                slot_date=slot_date,
                starts_at=payload.starts_at,
                ends_at=payload.ends_at,
                cutoff_at=payload.cutoff_at,
                max_orders=payload.max_orders,
                reserved_count=0,
                is_blocked=payload.is_blocked,
            )
            await repo.add_slot(slot)
            await repo.add_audit_log(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="SLOT_CREATED",
                    entity_type="fulfilment_slot",
                    entity_id=slot.id,
                    before_state=None,
                    after_state=_slot_audit_snapshot(slot),
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            try:
                await uow.commit()
            except IntegrityError as exc:
                await uow.rollback()
                error_text = str(exc).lower()
                if "uq_slots_type_starts" in error_text or "duplicate key" in error_text:
                    raise ConflictError(
                        "A fulfilment slot already exists for this slot_type and starts_at.",
                        code="SLOT_CONFLICT",
                    ) from exc
                raise
            return _to_slot_response(slot, now=now)

    async def generate_slots(
        self,
        payload: SlotGenerateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> SlotGenerateResponse:
        now = self._now_fn()
        base_date = payload.start_date or now.astimezone(STORE_TIMEZONE).date()

        candidates: dict[tuple[str, datetime], FulfilmentSlotModel] = {}
        duplicate_in_payload = 0
        for day_offset in range(payload.days):
            current_date = base_date + timedelta(days=day_offset)
            weekday = current_date.weekday()
            for tpl in payload.templates:
                if tpl.days_of_week is not None and weekday not in tpl.days_of_week:
                    continue
                starts_at, ends_at, cutoff_at = compute_slot_window_utc(
                    slot_date=current_date,
                    start_time=tpl.start_time,
                    end_time=tpl.end_time,
                    cutoff_minutes_before=tpl.cutoff_minutes_before,
                )
                key = (tpl.slot_type.value, starts_at)
                if key in candidates:
                    if not payload.skip_existing:
                        raise ConflictError(
                            "Duplicate slot_type and starts_at generated by request templates.",
                            code="SLOT_CONFLICT",
                        )
                    duplicate_in_payload += 1
                    continue
                candidates[key] = FulfilmentSlotModel(
                    id=uuid4(),
                    slot_type=tpl.slot_type.value,
                    slot_date=current_date,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    cutoff_at=cutoff_at,
                    max_orders=tpl.max_orders,
                    reserved_count=0,
                    is_blocked=tpl.is_blocked,
                )

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            ordered_candidates = [
                slot
                for _key, slot in sorted(
                    candidates.items(),
                    key=lambda item: (item[0][1], item[0][0]),
                )
            ]

            if payload.skip_existing:
                created_slots = await repo.add_slots_skip_conflicts(ordered_candidates)
                skipped_existing = duplicate_in_payload + (
                    len(ordered_candidates) - len(created_slots)
                )
                for slot in created_slots:
                    await repo.add_audit_log(
                        AuditLogModel(
                            actor_user_id=actor_user_id,
                            actor_role=actor_role.value,
                            action="SLOT_CREATED",
                            entity_type="fulfilment_slot",
                            entity_id=slot.id,
                            before_state=None,
                            after_state=_slot_audit_snapshot(slot),
                            ip_address=normalize_ip_for_inet(ip_address),
                            request_id=request_id,
                        )
                    )
                if created_slots:
                    await uow.commit()
            else:
                existing_keys = await repo.get_existing_type_starts(list(candidates.keys()))
                if existing_keys:
                    raise ConflictError(
                        "One or more generated slots conflict with existing slots.",
                        code="SLOT_CONFLICT",
                    )
                created_slots = ordered_candidates
                skipped_existing = duplicate_in_payload
                for slot in created_slots:
                    await repo.add_slot(slot)
                    await repo.add_audit_log(
                        AuditLogModel(
                            actor_user_id=actor_user_id,
                            actor_role=actor_role.value,
                            action="SLOT_CREATED",
                            entity_type="fulfilment_slot",
                            entity_id=slot.id,
                            before_state=None,
                            after_state=_slot_audit_snapshot(slot),
                            ip_address=normalize_ip_for_inet(ip_address),
                            request_id=request_id,
                        )
                    )
                if created_slots:
                    try:
                        await uow.commit()
                    except IntegrityError as exc:
                        await uow.rollback()
                        error_text = str(exc).lower()
                        if "uq_slots_type_starts" in error_text or "duplicate key" in error_text:
                            raise ConflictError(
                                "One or more generated slots conflict with existing slots.",
                                code="SLOT_CONFLICT",
                            ) from exc
                        raise

            return SlotGenerateResponse(
                created_count=len(created_slots),
                skipped_count=skipped_existing,
                items=[_to_slot_response(slot, now=now) for slot in created_slots],
            )

    async def update_slot(
        self,
        slot_id: UUID,
        payload: SlotUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> SlotResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            slot = await repo.get_slot_by_id(slot_id, for_update=True)
            if slot is None:
                raise NotFoundError("Fulfilment slot not found.", code="SLOT_NOT_FOUND")

            before_state = _slot_audit_snapshot(slot)
            fields = payload.model_fields_set

            if "max_orders" in fields and payload.max_orders is not None:
                if payload.max_orders < slot.reserved_count:
                    raise ConflictError(
                        (
                            f"Cannot reduce max_orders ({payload.max_orders}) below "
                            f"current reserved_count ({slot.reserved_count})."
                        ),
                        code="SLOT_CAPACITY_BELOW_RESERVED",
                    )
                slot.max_orders = payload.max_orders

            if "cutoff_at" in fields and payload.cutoff_at is not None:
                if ensure_utc(payload.cutoff_at) > ensure_utc(slot.starts_at):
                    raise ValidationDomainError(
                        "cutoff_at must be less than or equal to starts_at.",
                        code="INVALID_SLOT_CUTOFF",
                    )
                slot.cutoff_at = payload.cutoff_at

            if "is_blocked" in fields and payload.is_blocked is not None:
                slot.is_blocked = payload.is_blocked

            await repo.add_audit_log(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="SLOT_UPDATED",
                    entity_type="fulfilment_slot",
                    entity_id=slot.id,
                    before_state=before_state,
                    after_state=_slot_audit_snapshot(slot),
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            await uow.commit()
            return _to_slot_response(slot, now=now)

    async def reserve_slot(
        self,
        slot_id: UUID,
        *,
        expected_slot_type: FulfilmentType | None = None,
    ) -> SlotResponse:
        """Atomically lock and reserve 1 order capacity unit on a slot."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            slot = await reserve_slot_in_repo(
                repo,
                slot_id=slot_id,
                now=now,
                expected_slot_type=expected_slot_type,
            )
            await uow.commit()
            return _to_slot_response(slot, now=now)

    async def release_slot(self, slot_id: UUID) -> SlotResponse:
        """Atomically lock and release 1 order capacity unit on a slot."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            slot = await release_slot_in_repo(repo, slot_id=slot_id)
            await uow.commit()
            return _to_slot_response(slot, now=now)
