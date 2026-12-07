from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.money import to_decimal
from app.modules.catalogue.models import PricingUnit
from app.modules.inventory.models import MANUAL_INVENTORY_REASONS, InventoryMovementReason

_QTY_SCALE = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")
_MAX_ABS_QTY = Decimal("9999999.999")


def _parse_inventory_qty(value: object, *, allow_negative: bool = False) -> Decimal:
    if isinstance(value, float):
        raise ValueError("Binary float values are forbidden for inventory quantities.")
    if not isinstance(value, (Decimal, int, str)) or isinstance(value, bool):
        raise ValueError("Quantity must be a decimal string, Decimal, or integer.")
    dec = to_decimal(value)
    if abs(dec) > _MAX_ABS_QTY or dec != dec.quantize(_QTY_SCALE):
        raise ValueError("Quantity must fit Numeric(10, 3) with at most 3 decimal places.")
    if not allow_negative and dec < _ZERO_QTY:
        raise ValueError("Quantity must be non-negative.")
    return dec.quantize(_QTY_SCALE)


def _strip_optional_note(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class InventoryItemResponse(BaseModel):
    """Current inventory stock balance and low-stock status for a product."""

    product_id: UUID
    sku: str
    barcode: str | None
    product_name: str
    pricing_unit: PricingUnit
    unit_display_label: str
    is_active: bool
    on_hand_qty: Decimal
    reserved_qty: Decimal
    available_qty: Decimal
    low_stock_threshold: Decimal
    in_stock: bool
    low_stock: bool
    version: int
    updated_at: datetime


class InventoryListResponse(BaseModel):
    """Paginated store inventory listing."""

    items: list[InventoryItemResponse]
    total: int
    limit: int
    offset: int


class InventoryMovementResponse(BaseModel):
    """Serialized stock movement ledger entry."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_id: UUID
    delta_qty: Decimal
    reason: InventoryMovementReason
    reference_id: UUID | None
    note: str | None
    actor_user_id: UUID | None
    created_at: datetime


class InventoryMovementListResponse(BaseModel):
    """Paginated movement history for a product."""

    items: list[InventoryMovementResponse]
    total: int
    limit: int
    offset: int


class InventoryAdjustmentRequest(BaseModel):
    """Store manager payload for manual stock adjustment or threshold updates."""

    reason: InventoryMovementReason | None = None
    delta_qty: Decimal | None = None
    counted_qty: Decimal | None = None
    low_stock_threshold: Decimal | None = None
    note: str | None = Field(default=None, max_length=300)
    expected_version: int | None = Field(default=None, ge=1)

    @field_validator("delta_qty", mode="before")
    @classmethod
    def _validate_delta_qty(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_inventory_qty(value, allow_negative=True)

    @field_validator("counted_qty", "low_stock_threshold", mode="before")
    @classmethod
    def _validate_non_negative_qty(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        return _parse_inventory_qty(value, allow_negative=False)

    @field_validator("note")
    @classmethod
    def _normalize_note(cls, value: str | None) -> str | None:
        return _strip_optional_note(value)

    @model_validator(mode="after")
    def _validate_adjustment_rules(self) -> "InventoryAdjustmentRequest":
        if self.delta_qty is not None and self.counted_qty is not None:
            raise ValueError("Provide either delta_qty or counted_qty, not both.")

        has_qty_change = self.delta_qty is not None or self.counted_qty is not None
        if not has_qty_change and self.low_stock_threshold is None:
            raise ValueError(
                "At least one of delta_qty, counted_qty, or low_stock_threshold is required."
            )

        if has_qty_change:
            if self.reason is None:
                raise ValueError("reason is required when adjusting stock quantities.")
            if self.reason not in MANUAL_INVENTORY_REASONS:
                raise ValueError(
                    "Manual adjustments only accept RESTOCK, STOCK_TAKE, DAMAGE, or EXPIRY."
                )

        if self.counted_qty is not None and self.reason != InventoryMovementReason.STOCK_TAKE:
            raise ValueError("counted_qty is only valid when reason is STOCK_TAKE.")

        if self.delta_qty is not None:
            if self.delta_qty == _ZERO_QTY:
                raise ValueError("delta_qty cannot be zero.")
            if self.reason == InventoryMovementReason.RESTOCK and self.delta_qty <= _ZERO_QTY:
                raise ValueError("RESTOCK adjustments require a positive delta_qty.")
            if (
                self.reason in (InventoryMovementReason.DAMAGE, InventoryMovementReason.EXPIRY)
                and self.delta_qty >= _ZERO_QTY
            ):
                raise ValueError("DAMAGE and EXPIRY adjustments require a negative delta_qty.")

        return self


class InventoryAdjustmentResponse(BaseModel):
    """Updated inventory balance alongside the recorded ledger movement (if any)."""

    item: InventoryItemResponse
    movement: InventoryMovementResponse | None


class BulkInventoryImportResponse(BaseModel):
    """Summary of an atomic CSV bulk stock-take import."""

    batch_id: UUID
    processed_count: int
    adjusted_count: int
    skipped_count: int
    items: list[InventoryItemResponse]
