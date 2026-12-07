import csv
import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID, uuid4

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.money import to_decimal
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.audit.repository import AuditLogRepository, SqlAlchemyAuditLogRepository
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.catalogue.service import normalize_ip_for_inet
from app.modules.inventory.models import (
    MANUAL_INVENTORY_REASONS,
    InventoryItemModel,
    InventoryMovementModel,
    InventoryMovementReason,
)
from app.modules.inventory.repository import InventoryRepository, SqlAlchemyInventoryRepository
from app.modules.inventory.schemas import (
    BulkInventoryImportResponse,
    InventoryAdjustmentRequest,
    InventoryAdjustmentResponse,
    InventoryItemResponse,
    InventoryListResponse,
    InventoryMovementListResponse,
    InventoryMovementResponse,
)

_QTY_SCALE = Decimal("0.001")
_UNIT_SCALE = Decimal("1")
_ZERO_QTY = Decimal("0.000")
_MAX_ABS_QTY = Decimal("9999999.999")
_MAX_CSV_BYTES = 2 * 1024 * 1024
_MAX_CSV_ROWS = 5000
_MAX_EXPORT_ROWS = 10000


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _validate_quantity_for_product(
    qty: Decimal,
    pricing_unit: PricingUnit,
    *,
    label: str,
) -> Decimal:
    if abs(qty) > _MAX_ABS_QTY or qty != qty.quantize(_QTY_SCALE):
        raise ValidationDomainError(
            f"{label} exceeds Numeric(10, 3) precision or scale limits.",
            code="INVALID_QUANTITY",
        )
    if pricing_unit == PricingUnit.UNIT and qty != qty.quantize(_UNIT_SCALE):
        raise ValidationDomainError(
            f"{label} for UNIT-priced products must be a whole-number quantity.",
            code="INVALID_QUANTITY",
        )
    return qty.quantize(_QTY_SCALE)


def _to_inventory_item_response(
    inventory: InventoryItemModel,
    product: ProductModel,
) -> InventoryItemResponse:
    available_qty = max(_ZERO_QTY, inventory.on_hand_qty - inventory.reserved_qty).quantize(
        _QTY_SCALE
    )
    in_stock = available_qty > _ZERO_QTY
    low_stock = available_qty <= inventory.low_stock_threshold
    return InventoryItemResponse(
        product_id=product.id,
        sku=product.sku,
        barcode=product.barcode,
        product_name=product.name,
        pricing_unit=PricingUnit(product.pricing_unit),
        unit_display_label=product.unit_display_label,
        is_active=product.is_active,
        on_hand_qty=inventory.on_hand_qty.quantize(_QTY_SCALE),
        reserved_qty=inventory.reserved_qty.quantize(_QTY_SCALE),
        available_qty=available_qty,
        low_stock_threshold=inventory.low_stock_threshold.quantize(_QTY_SCALE),
        in_stock=in_stock,
        low_stock=low_stock,
        version=inventory.version,
        updated_at=inventory.updated_at,
    )


@dataclass(frozen=True, slots=True)
class _ParsedCsvRow:
    row_number: int
    sku: str
    counted_qty: Decimal
    low_stock_threshold: Decimal | None
    reason: InventoryMovementReason
    note: str | None


def _parse_csv_decimal(
    raw: str,
    *,
    field: str,
    row_number: int,
    sku: str,
) -> Decimal:
    try:
        dec = to_decimal(raw.strip())
    except (ValueError, InvalidOperation) as exc:
        raise ValidationDomainError(
            f"Invalid numeric value for {field} on CSV row {row_number}.",
            code="INVALID_CSV_ROW",
            details=[{"row": row_number, "sku": sku, "field": field}],
        ) from exc
    if dec < _ZERO_QTY or abs(dec) > _MAX_ABS_QTY or dec != dec.quantize(_QTY_SCALE):
        raise ValidationDomainError(
            f"{field} on CSV row {row_number} must be non-negative Numeric(10, 3).",
            code="INVALID_CSV_ROW",
            details=[{"row": row_number, "sku": sku, "field": field}],
        )
    return dec.quantize(_QTY_SCALE)


def _parse_bulk_csv(raw_bytes: bytes) -> list[_ParsedCsvRow]:
    if not raw_bytes:
        raise ValidationDomainError("CSV file must not be empty.", code="EMPTY_CSV")
    if len(raw_bytes) > _MAX_CSV_BYTES:
        raise ValidationDomainError(
            "CSV file exceeds the 2 MiB maximum upload limit.",
            code="CSV_TOO_LARGE",
        )
    try:
        decoded = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValidationDomainError(
            "CSV file must be valid UTF-8 encoded text.",
            code="INVALID_CSV_ENCODING",
        ) from exc

    reader = csv.DictReader(io.StringIO(decoded, newline=""))
    if reader.fieldnames is None:
        raise ValidationDomainError("CSV header row is required.", code="INVALID_CSV_FORMAT")

    normalized_headers = [header.strip().lower() for header in reader.fieldnames if header]
    if "sku" not in normalized_headers or "counted_qty" not in normalized_headers:
        raise ValidationDomainError(
            "CSV header must include 'sku' and 'counted_qty' columns.",
            code="INVALID_CSV_FORMAT",
        )

    parsed_rows: list[_ParsedCsvRow] = []
    seen_skus: dict[str, int] = {}

    for row_number, raw_row in enumerate(reader, start=2):
        if len(parsed_rows) >= _MAX_CSV_ROWS:
            raise ValidationDomainError(
                f"CSV exceeds maximum allowed {_MAX_CSV_ROWS} data rows.",
                code="CSV_TOO_MANY_ROWS",
            )
        if None in raw_row:
            raise ValidationDomainError(
                f"Unexpected extra column(s) on CSV row {row_number}.",
                code="INVALID_CSV_ROW",
                details=[{"row": row_number, "field": "columns"}],
            )
        normalized = {
            (key.strip().lower() if key is not None else ""): (val if isinstance(val, str) else "")
            for key, val in raw_row.items()
        }
        if not any(v.strip() for v in normalized.values()):
            continue

        sku = normalized.get("sku", "").strip()
        if not sku:
            raise ValidationDomainError(
                f"Missing SKU on CSV row {row_number}.",
                code="INVALID_CSV_ROW",
                details=[{"row": row_number, "field": "sku"}],
            )
        if sku in seen_skus:
            raise ValidationDomainError(
                f"Duplicate SKU '{sku}' in CSV (rows {seen_skus[sku]} and {row_number}).",
                code="DUPLICATE_CSV_SKU",
                details=[{"row": row_number, "first_row": seen_skus[sku], "sku": sku}],
            )
        seen_skus[sku] = row_number

        raw_counted = normalized.get("counted_qty", "").strip()
        if not raw_counted:
            raise ValidationDomainError(
                f"Missing counted_qty for SKU '{sku}' on CSV row {row_number}.",
                code="INVALID_CSV_ROW",
                details=[{"row": row_number, "sku": sku, "field": "counted_qty"}],
            )
        counted_qty = _parse_csv_decimal(
            raw_counted, field="counted_qty", row_number=row_number, sku=sku
        )

        raw_threshold = normalized.get("low_stock_threshold", "").strip()
        threshold = (
            _parse_csv_decimal(
                raw_threshold,
                field="low_stock_threshold",
                row_number=row_number,
                sku=sku,
            )
            if raw_threshold
            else None
        )

        raw_reason = normalized.get("reason", "").strip().upper()
        if raw_reason:
            try:
                reason = InventoryMovementReason(raw_reason)
            except ValueError as exc:
                raise ValidationDomainError(
                    f"Unsupported reason '{raw_reason}' on CSV row {row_number}.",
                    code="INVALID_CSV_ROW",
                    details=[{"row": row_number, "sku": sku, "field": "reason"}],
                ) from exc
            if reason not in MANUAL_INVENTORY_REASONS:
                raise ValidationDomainError(
                    f"Reason '{raw_reason}' is forbidden for manual CSV import.",
                    code="INVALID_CSV_ROW",
                    details=[{"row": row_number, "sku": sku, "field": "reason"}],
                )
        else:
            # Explicit documented default when reason is omitted in CSV stock-take uploads.
            reason = InventoryMovementReason.STOCK_TAKE

        raw_note = normalized.get("note", "").strip()
        note = raw_note or None
        if note is not None and len(note) > 300:
            raise ValidationDomainError(
                f"Note exceeds 300 characters on CSV row {row_number}.",
                code="INVALID_CSV_ROW",
                details=[{"row": row_number, "sku": sku, "field": "note"}],
            )

        parsed_rows.append(
            _ParsedCsvRow(
                row_number=row_number,
                sku=sku,
                counted_qty=counted_qty,
                low_stock_threshold=threshold,
                reason=reason,
                note=note,
            )
        )

    if not parsed_rows:
        raise ValidationDomainError("CSV file contains no inventory rows.", code="EMPTY_CSV")
    return parsed_rows


class InventoryService:
    """Domain service for real-time inventory balances, movements, adjustments, and CSV imports."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        inventory_repo_factory: Callable[
            [Any], InventoryRepository
        ] = SqlAlchemyInventoryRepository,
        audit_repo_factory: Callable[[Any], AuditLogRepository] = SqlAlchemyAuditLogRepository,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._inventory_repo_factory = inventory_repo_factory
        self._audit_repo_factory = audit_repo_factory
        self._clock = clock

    async def list_inventory(
        self,
        *,
        q: str | None = None,
        low_stock_only: bool = False,
        out_of_stock_only: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> InventoryListResponse:
        """List paginated stock levels, reserved quantities, and low-stock indicators."""
        async with self._uow_factory() as uow:
            repo = self._inventory_repo_factory(uow.session)
            rows, total = await repo.list_inventory_items(
                q=q,
                low_stock_only=low_stock_only,
                out_of_stock_only=out_of_stock_only,
                limit=limit,
                offset=offset,
            )
            return InventoryListResponse(
                items=[_to_inventory_item_response(inv, prod) for inv, prod in rows],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def export_inventory_csv(
        self,
        *,
        q: str | None = None,
        low_stock_only: bool = False,
        out_of_stock_only: bool = False,
    ) -> str:
        """Export current stock balances in the bulk-import stock-take CSV format."""
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(["sku", "counted_qty", "low_stock_threshold", "reason", "note"])

        async with self._uow_factory() as uow:
            repo = self._inventory_repo_factory(uow.session)
            rows, total = await repo.list_inventory_items(
                q=q,
                low_stock_only=low_stock_only,
                out_of_stock_only=out_of_stock_only,
                limit=_MAX_EXPORT_ROWS,
                offset=0,
            )
            if total > _MAX_EXPORT_ROWS:
                raise ValidationDomainError(
                    f"Export matches {total} SKUs, which exceeds the {_MAX_EXPORT_ROWS:,}-row "
                    "export limit. Apply a search term or stock filter before exporting.",
                    code="INVENTORY_EXPORT_TOO_LARGE",
                    details=[{"total": total, "max_rows": _MAX_EXPORT_ROWS}],
                )
            for inv, prod in rows:
                writer.writerow(
                    [
                        prod.sku,
                        str(inv.on_hand_qty.quantize(_QTY_SCALE)),
                        str(inv.low_stock_threshold.quantize(_QTY_SCALE)),
                        InventoryMovementReason.STOCK_TAKE.value,
                        "",
                    ]
                )
        return output.getvalue()

    async def list_movements(
        self,
        product_id: UUID,
        *,
        reason: InventoryMovementReason | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> InventoryMovementListResponse:
        """Return reverse-chronological stock movement history for a product."""
        async with self._uow_factory() as uow:
            repo = self._inventory_repo_factory(uow.session)
            if await repo.get_inventory_with_product(product_id) is None:
                raise NotFoundError("Product inventory not found.", code="PRODUCT_NOT_FOUND")
            rows, total = await repo.list_movements(
                product_id,
                reason=reason,
                limit=limit,
                offset=offset,
            )
            return InventoryMovementListResponse(
                items=[InventoryMovementResponse.model_validate(row) for row in rows],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def adjust_inventory(
        self,
        product_id: UUID,
        payload: InventoryAdjustmentRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> InventoryAdjustmentResponse:
        """Adjust stock balance and/or low-stock threshold atomically under row lock."""
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._inventory_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            pair = await repo.get_inventory_with_product(product_id, for_update=True)
            if pair is None:
                raise NotFoundError("Product inventory not found.", code="PRODUCT_NOT_FOUND")
            inventory, product = pair
            if (
                payload.expected_version is not None
                and inventory.version != payload.expected_version
            ):
                raise ConflictError(
                    "Stock record was updated by another user. Refresh and retry.",
                    code="INVENTORY_VERSION_CONFLICT",
                    details=[
                        {
                            "product_id": str(product.id),
                            "sku": product.sku,
                            "expected_version": payload.expected_version,
                            "current_version": inventory.version,
                        }
                    ],
                )
            pricing_unit = PricingUnit(product.pricing_unit)

            before_state: dict[str, Any] = {
                "on_hand_qty": str(inventory.on_hand_qty),
                "reserved_qty": str(inventory.reserved_qty),
                "low_stock_threshold": str(inventory.low_stock_threshold),
                "version": inventory.version,
            }

            movement: InventoryMovementModel | None = None
            if payload.delta_qty is not None or payload.counted_qty is not None:
                assert payload.reason is not None
                if payload.counted_qty is not None:
                    validated_counted = _validate_quantity_for_product(
                        payload.counted_qty, pricing_unit, label="counted_qty"
                    )
                    effective_delta = (validated_counted - inventory.on_hand_qty).quantize(
                        _QTY_SCALE
                    )
                    new_on_hand = validated_counted
                else:
                    assert payload.delta_qty is not None
                    effective_delta = _validate_quantity_for_product(
                        payload.delta_qty, pricing_unit, label="delta_qty"
                    )
                    new_on_hand = (inventory.on_hand_qty + effective_delta).quantize(_QTY_SCALE)

                if new_on_hand < _ZERO_QTY or new_on_hand < inventory.reserved_qty:
                    raise ConflictError(
                        "Resulting on_hand_qty cannot be negative or below reserved_qty.",
                        code="STOCK_BELOW_RESERVED",
                        details=[
                            {
                                "product_id": str(product.id),
                                "sku": product.sku,
                                "reserved_qty": str(inventory.reserved_qty),
                                "requested_on_hand_qty": str(new_on_hand),
                            }
                        ],
                    )
                inventory.on_hand_qty = new_on_hand
                movement = await repo.add_movement(
                    InventoryMovementModel(
                        id=uuid4(),
                        product_id=product.id,
                        delta_qty=effective_delta,
                        reason=payload.reason.value,
                        reference_id=None,
                        note=payload.note,
                        actor_user_id=actor_user_id,
                        created_at=now,
                    )
                )

            if payload.low_stock_threshold is not None:
                inventory.low_stock_threshold = _validate_quantity_for_product(
                    payload.low_stock_threshold,
                    pricing_unit,
                    label="low_stock_threshold",
                )

            inventory.version += 1
            inventory.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="INVENTORY_ADJUSTED"
                    if movement is not None
                    else "INVENTORY_THRESHOLD_UPDATED",
                    entity_type="inventory_item",
                    entity_id=product.id,
                    before_state=before_state,
                    after_state={
                        "on_hand_qty": str(inventory.on_hand_qty),
                        "reserved_qty": str(inventory.reserved_qty),
                        "low_stock_threshold": str(inventory.low_stock_threshold),
                        "version": inventory.version,
                        "reason": (
                            payload.reason.value
                            if movement is not None and payload.reason
                            else None
                        ),
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            return InventoryAdjustmentResponse(
                item=_to_inventory_item_response(inventory, product),
                movement=(
                    InventoryMovementResponse.model_validate(movement)
                    if movement is not None
                    else None
                ),
            )

    async def bulk_import_csv(
        self,
        raw_csv: bytes,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None,
        request_id: str | None,
    ) -> BulkInventoryImportResponse:
        """Atomically import a stock-take CSV while locking rows in product_id ASC order."""
        parsed_rows = _parse_bulk_csv(raw_csv)
        now = self._clock()
        batch_id = uuid4()

        async with self._uow_factory() as uow:
            repo = self._inventory_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            products_by_sku = await repo.get_products_by_skus([row.sku for row in parsed_rows])
            missing = [
                {"row": row.row_number, "sku": row.sku}
                for row in parsed_rows
                if row.sku not in products_by_sku
            ]
            if missing:
                raise NotFoundError(
                    "CSV contains one or more unknown SKUs.",
                    code="UNKNOWN_SKU",
                    details=missing,
                )

            rows_by_product_id: dict[UUID, tuple[_ParsedCsvRow, ProductModel]] = {}
            for row in parsed_rows:
                product = products_by_sku[row.sku]
                pricing_unit = PricingUnit(product.pricing_unit)
                _validate_quantity_for_product(row.counted_qty, pricing_unit, label="counted_qty")
                if row.low_stock_threshold is not None:
                    _validate_quantity_for_product(
                        row.low_stock_threshold,
                        pricing_unit,
                        label="low_stock_threshold",
                    )
                rows_by_product_id[product.id] = (row, product)

            # Lock inventory rows strictly in global product_id ASC order
            ordered_ids = sorted(rows_by_product_id)
            locked_inventory = await repo.lock_inventory_items_ordered(ordered_ids)

            if len(locked_inventory) != len(ordered_ids):
                missing_inv = [
                    {"product_id": str(pid)} for pid in ordered_ids if pid not in locked_inventory
                ]
                raise NotFoundError(
                    "Inventory record missing for one or more CSV products.",
                    code="INVENTORY_NOT_FOUND",
                    details=missing_inv,
                )

            below_reserved: list[dict[str, Any]] = []
            reason_conflicts: list[dict[str, Any]] = []
            for pid in ordered_ids:
                row, product = rows_by_product_id[pid]
                inv = locked_inventory[pid]
                if row.counted_qty < inv.reserved_qty:
                    below_reserved.append(
                        {
                            "row": row.row_number,
                            "sku": product.sku,
                            "counted_qty": str(row.counted_qty),
                            "reserved_qty": str(inv.reserved_qty),
                        }
                    )
                delta = (row.counted_qty - inv.on_hand_qty).quantize(_QTY_SCALE)
                is_invalid_restock = (
                    delta < _ZERO_QTY and row.reason == InventoryMovementReason.RESTOCK
                )
                is_invalid_loss = delta > _ZERO_QTY and row.reason in (
                    InventoryMovementReason.DAMAGE,
                    InventoryMovementReason.EXPIRY,
                )
                if is_invalid_restock or is_invalid_loss:
                    reason_conflicts.append(
                        {
                            "row": row.row_number,
                            "sku": product.sku,
                            "field": "reason",
                            "reason": row.reason.value,
                            "delta_qty": str(delta),
                            "current_on_hand_qty": str(inv.on_hand_qty.quantize(_QTY_SCALE)),
                            "counted_qty": str(row.counted_qty),
                        }
                    )
            if below_reserved:
                raise ConflictError(
                    "Counted quantity cannot be below currently reserved_qty.",
                    code="STOCK_BELOW_RESERVED",
                    details=below_reserved,
                )
            if reason_conflicts:
                raise ValidationDomainError(
                    "CSV reason conflicts with stock delta direction: RESTOCK requires positive "
                    "delta and DAMAGE/EXPIRY require negative delta.",
                    code="INVALID_CSV_ADJUSTMENT",
                    details=reason_conflicts,
                )

            adjusted_count = 0
            skipped_count = 0
            adjusted_skus: list[str] = []
            response_items: list[InventoryItemResponse] = []
            for pid in ordered_ids:
                row, product = rows_by_product_id[pid]
                inv = locked_inventory[pid]
                delta = (row.counted_qty - inv.on_hand_qty).quantize(_QTY_SCALE)
                threshold_changed = (
                    row.low_stock_threshold is not None
                    and row.low_stock_threshold != inv.low_stock_threshold.quantize(_QTY_SCALE)
                )
                if delta == _ZERO_QTY and not threshold_changed:
                    skipped_count += 1
                    response_items.append(_to_inventory_item_response(inv, product))
                    continue

                adjusted_count += 1
                adjusted_skus.append(product.sku)
                if delta != _ZERO_QTY:
                    inv.on_hand_qty = row.counted_qty
                    await repo.add_movement(
                        InventoryMovementModel(
                            id=uuid4(),
                            product_id=pid,
                            delta_qty=delta,
                            reason=row.reason.value,
                            reference_id=batch_id,
                            note=row.note,
                            actor_user_id=actor_user_id,
                            created_at=now,
                        )
                    )
                if threshold_changed and row.low_stock_threshold is not None:
                    inv.low_stock_threshold = row.low_stock_threshold
                inv.version += 1
                inv.updated_at = now
                response_items.append(_to_inventory_item_response(inv, product))

            await audit_repo.add_entry(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="INVENTORY_BULK_IMPORTED",
                    entity_type="inventory_batch",
                    entity_id=batch_id,
                    before_state=None,
                    after_state={
                        "batch_id": str(batch_id),
                        "processed_count": len(parsed_rows),
                        "adjusted_count": adjusted_count,
                        "skipped_count": skipped_count,
                        "adjusted_skus": adjusted_skus[:50],
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id[:64] if request_id else None,
                    created_at=now,
                )
            )
            await uow.commit()
            return BulkInventoryImportResponse(
                batch_id=batch_id,
                processed_count=len(parsed_rows),
                adjusted_count=adjusted_count,
                skipped_count=skipped_count,
                items=response_items,
            )
