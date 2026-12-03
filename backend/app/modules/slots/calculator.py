from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.exceptions import SlotFullError, ValidationDomainError
from app.core.money import ZERO_EUR, quantize_eur, to_decimal
from app.modules.customers.eircode import normalize_and_validate_eircode
from app.modules.pricing_vat.models import StoreSettingsModel
from app.modules.slots.models import FulfilmentSlotModel, FulfilmentType


def _last_sunday(year: int, month: int) -> date:
    end_of_month = date(year, month, 31)
    offset = (end_of_month.weekday() + 1) % 7
    return end_of_month - timedelta(days=offset)


class _EuropeDublinFallbackTz(tzinfo):
    """Pure-stdlib Europe/Dublin DST (GMT/IST) fallback when tzdata is absent on Windows."""

    def _is_ist_local(self, dt: datetime | None) -> bool:
        if dt is None:
            return False
        start_local = datetime.combine(_last_sunday(dt.year, 3), time(1, 0))
        end_local = datetime.combine(_last_sunday(dt.year, 10), time(1, 0))
        naive = dt.replace(tzinfo=None)
        return start_local <= naive < end_local

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=1) if self._is_ist_local(dt) else timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=1) if self._is_ist_local(dt) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "IST" if self._is_ist_local(dt) else "GMT"

    def fromutc(self, dt: datetime) -> datetime:
        start_utc = datetime.combine(_last_sunday(dt.year, 3), time(1, 0))
        end_utc = datetime.combine(_last_sunday(dt.year, 10), time(1, 0))
        utc_naive = dt.replace(tzinfo=None)
        if start_utc <= utc_naive < end_utc:
            return dt + timedelta(hours=1)
        return dt


try:
    STORE_TIMEZONE: tzinfo = ZoneInfo("Europe/Dublin")
except ZoneInfoNotFoundError:
    STORE_TIMEZONE = _EuropeDublinFallbackTz()


def ensure_utc(value: datetime) -> datetime:
    """Normalize a datetime to UTC (assuming UTC if naive in memory tests)."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def dublin_local_to_utc(slot_date: date, local_time: time) -> datetime:
    """Convert a local Europe/Dublin calendar date + wall time to UTC."""
    naive = datetime.combine(slot_date, local_time)
    return naive.replace(tzinfo=STORE_TIMEZONE).astimezone(UTC)


def compute_slot_window_utc(
    *,
    slot_date: date,
    start_time: time,
    end_time: time,
    cutoff_minutes_before: int,
) -> tuple[datetime, datetime, datetime]:
    """Build UTC `(starts_at, ends_at, cutoff_at)` from store-local calendar schedule."""
    if end_time <= start_time:
        raise ValidationDomainError(
            "Slot end_time must be strictly later than start_time.",
            code="INVALID_SLOT_WINDOW",
        )
    if cutoff_minutes_before < 0:
        raise ValidationDomainError(
            "cutoff_minutes_before cannot be negative.",
            code="INVALID_SLOT_CUTOFF",
        )
    starts_at = dublin_local_to_utc(slot_date, start_time)
    ends_at = dublin_local_to_utc(slot_date, end_time)
    if ends_at <= starts_at:
        raise ValidationDomainError(
            "Slot ends_at must be strictly later than starts_at.",
            code="INVALID_SLOT_WINDOW",
        )
    cutoff_at = starts_at - timedelta(minutes=cutoff_minutes_before)
    return starts_at, ends_at, cutoff_at


def slot_unavailability_reason(
    slot: FulfilmentSlotModel,
    *,
    now: datetime,
    expected_slot_type: FulfilmentType | None = None,
) -> tuple[str, str] | None:
    """Return `(reason_code, message)` if a slot cannot accept bookings, else `None`."""
    if expected_slot_type is not None and slot.slot_type != expected_slot_type.value:
        return (
            "SLOT_TYPE_MISMATCH",
            f"Slot is for {slot.slot_type}, not {expected_slot_type.value}.",
        )
    if slot.is_blocked:
        return ("SLOT_BLOCKED", "The selected fulfilment slot is currently blocked.")
    if ensure_utc(now) >= ensure_utc(slot.cutoff_at):
        return (
            "SLOT_CUTOFF_PASSED",
            "The order cutoff time for this fulfilment slot has passed.",
        )
    if slot.reserved_count >= slot.max_orders:
        return (
            "SLOT_FULL",
            "The selected fulfilment slot has reached capacity.",
        )
    return None


def assert_slot_bookable(
    slot: FulfilmentSlotModel,
    *,
    now: datetime,
    expected_slot_type: FulfilmentType | None = None,
) -> None:
    """Raise an appropriate domain error if the slot cannot be booked right now."""
    reason = slot_unavailability_reason(
        slot,
        now=now,
        expected_slot_type=expected_slot_type,
    )
    if reason is None:
        return
    reason_code, message = reason
    if reason_code == "SLOT_FULL":
        raise SlotFullError(message)
    raise ValidationDomainError(message, code=reason_code)


@dataclass(frozen=True)
class FulfilmentQuoteResult:
    """Eircode serviceability outcome and authoritative delivery/collection fee quote."""

    slot_type: FulfilmentType
    serviceable: bool
    reason_code: str | None
    message: str | None
    normalized_eircode: str | None
    matched_prefix: str | None
    merchandise_subtotal_incl_vat: Decimal
    fee_incl_vat: Decimal
    min_order_eur: Decimal
    meets_min_order: bool
    free_delivery_threshold_eur: Decimal | None
    free_delivery_applied: bool


def match_eircode_prefix(
    eircode: str,
    allowed_prefixes: Sequence[str],
) -> tuple[str, str | None]:
    """Validate and normalize an Irish Eircode and match against allowed prefixes."""
    try:
        normalized = normalize_and_validate_eircode(eircode)
    except ValueError as exc:
        raise ValidationDomainError(str(exc), code="INVALID_EIRCODE") from exc

    compact = normalized.replace(" ", "")
    cleaned_prefixes = sorted(
        {p.strip().upper().replace(" ", "") for p in allowed_prefixes if p.strip()},
        key=len,
        reverse=True,
    )
    for prefix in cleaned_prefixes:
        if compact.startswith(prefix):
            return normalized, prefix
    return normalized, None


def evaluate_serviceability_and_fees(
    *,
    slot_type: FulfilmentType,
    settings: StoreSettingsModel | None,
    eircode: str | None = None,
    merchandise_subtotal_incl_vat: Decimal = ZERO_EUR,
) -> FulfilmentQuoteResult:
    """Evaluate Eircode delivery coverage and delivery/collection fees from StoreSettings."""
    subtotal = quantize_eur(to_decimal(merchandise_subtotal_incl_vat))
    if subtotal < ZERO_EUR:
        raise ValidationDomainError(
            "merchandise_subtotal_incl_vat cannot be negative.",
            code="INVALID_SUBTOTAL",
        )

    min_order_eur = quantize_eur(settings.min_order_eur) if settings is not None else ZERO_EUR
    meets_min_order = subtotal >= min_order_eur

    if slot_type == FulfilmentType.COLLECTION:
        normalized_eircode: str | None = None
        if eircode is not None and eircode.strip():
            normalized_eircode, _ = match_eircode_prefix(eircode, ())
        fee_incl_vat = (
            quantize_eur(settings.collection_fee_eur) if settings is not None else ZERO_EUR
        )
        return FulfilmentQuoteResult(
            slot_type=slot_type,
            serviceable=True,
            reason_code=None,
            message=None,
            normalized_eircode=normalized_eircode,
            matched_prefix=None,
            merchandise_subtotal_incl_vat=subtotal,
            fee_incl_vat=fee_incl_vat,
            min_order_eur=min_order_eur,
            meets_min_order=meets_min_order,
            free_delivery_threshold_eur=None,
            free_delivery_applied=False,
        )

    # DELIVERY mode: check Eircode + store allowed_eircode_prefixes and delivery fee tiers
    base_delivery_fee = (
        quantize_eur(settings.delivery_fee_eur) if settings is not None else ZERO_EUR
    )
    free_threshold = (
        quantize_eur(settings.free_delivery_threshold_eur)
        if settings is not None and settings.free_delivery_threshold_eur is not None
        else None
    )
    free_delivery_applied = bool(free_threshold is not None and subtotal >= free_threshold)
    delivery_fee = ZERO_EUR if free_delivery_applied else base_delivery_fee

    allowed_prefixes = list(settings.allowed_eircode_prefixes) if settings is not None else []

    if eircode is None or not eircode.strip():
        return FulfilmentQuoteResult(
            slot_type=slot_type,
            serviceable=False,
            reason_code="EIRCODE_REQUIRED",
            message="An Irish Eircode is required to check home delivery serviceability.",
            normalized_eircode=None,
            matched_prefix=None,
            merchandise_subtotal_incl_vat=subtotal,
            fee_incl_vat=delivery_fee,
            min_order_eur=min_order_eur,
            meets_min_order=meets_min_order,
            free_delivery_threshold_eur=free_threshold,
            free_delivery_applied=free_delivery_applied,
        )

    normalized_eircode, matched_prefix = match_eircode_prefix(eircode, allowed_prefixes)
    if not allowed_prefixes:
        return FulfilmentQuoteResult(
            slot_type=slot_type,
            serviceable=False,
            reason_code="DELIVERY_COVERAGE_UNCONFIGURED",
            message="Delivery Eircode coverage has not been configured yet.",
            normalized_eircode=normalized_eircode,
            matched_prefix=None,
            merchandise_subtotal_incl_vat=subtotal,
            fee_incl_vat=delivery_fee,
            min_order_eur=min_order_eur,
            meets_min_order=meets_min_order,
            free_delivery_threshold_eur=free_threshold,
            free_delivery_applied=free_delivery_applied,
        )

    if matched_prefix is None:
        return FulfilmentQuoteResult(
            slot_type=slot_type,
            serviceable=False,
            reason_code="EIRCODE_OUT_OF_AREA",
            message=(f"Home delivery is not currently available for Eircode {normalized_eircode}."),
            normalized_eircode=normalized_eircode,
            matched_prefix=None,
            merchandise_subtotal_incl_vat=subtotal,
            fee_incl_vat=delivery_fee,
            min_order_eur=min_order_eur,
            meets_min_order=meets_min_order,
            free_delivery_threshold_eur=free_threshold,
            free_delivery_applied=free_delivery_applied,
        )

    return FulfilmentQuoteResult(
        slot_type=slot_type,
        serviceable=True,
        reason_code=None,
        message=None,
        normalized_eircode=normalized_eircode,
        matched_prefix=matched_prefix,
        merchandise_subtotal_incl_vat=subtotal,
        fee_incl_vat=delivery_fee,
        min_order_eur=min_order_eur,
        meets_min_order=meets_min_order,
        free_delivery_threshold_eur=free_threshold,
        free_delivery_applied=free_delivery_applied,
    )
