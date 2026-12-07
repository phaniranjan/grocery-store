import hashlib
import json
import math
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.money import ZERO_EUR, quantize_eur
from app.core.security import UserRole
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.audit.repository import AuditLogRepository, SqlAlchemyAuditLogRepository
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.catalogue.service import normalize_ip_for_inet
from app.modules.inventory.models import (
    InventoryMovementModel,
    InventoryMovementReason,
)
from app.modules.inventory.repository import InventoryRepository, SqlAlchemyInventoryRepository
from app.modules.purchasing.models import (
    GoodsReceiptItemModel,
    GoodsReceiptModel,
    PurchaseOrderItemModel,
    PurchaseOrderModel,
    PurchaseOrderStatus,
    SupplierModel,
    SupplierProductModel,
)
from app.modules.purchasing.repository import (
    PurchaseOrderSummaryRecord,
    PurchasingRepository,
    SqlAlchemyPurchasingRepository,
    SupplierAggregatesRecord,
    SupplierProductJoinedRecord,
)
from app.modules.purchasing.schemas import (
    DraftPurchaseOrderFromLowStockRequest,
    GoodsReceiptCreateRequest,
    GoodsReceiptItemResponse,
    GoodsReceiptResponse,
    GoodsReceiptResultResponse,
    PurchaseOrderCancelRequest,
    PurchaseOrderCloseShortRequest,
    PurchaseOrderCreateRequest,
    PurchaseOrderDetailResponse,
    PurchaseOrderItemResponse,
    PurchaseOrderLineInput,
    PurchaseOrderListResponse,
    PurchaseOrderSummaryResponse,
    PurchaseOrderUpdateRequest,
    SupplierCreateRequest,
    SupplierDetailResponse,
    SupplierListResponse,
    SupplierProductResponse,
    SupplierProductUpsertRequest,
    SupplierSummaryResponse,
    SupplierUpdateRequest,
)

_QTY_SCALE = Decimal("0.001")
_UNIT_SCALE = Decimal("1")
_ZERO_QTY = Decimal("0.000")
_MAX_QTY = Decimal("9999999.999")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _generate_doc_number(prefix: str, now: datetime) -> str:
    stamp = now.astimezone(UTC).strftime("%Y%m%d")
    suffix = uuid4().hex[:6].upper()
    return f"{prefix}-{stamp}-{suffix}"


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _validate_qty(
    qty: Decimal,
    pricing_unit: PricingUnit,
    *,
    label: str,
    allow_zero: bool = False,
) -> Decimal:
    if qty < _ZERO_QTY or (not allow_zero and qty <= _ZERO_QTY):
        raise ValidationDomainError(
            f"{label} must be {'non-negative' if allow_zero else 'greater than zero'}.",
            code="INVALID_QUANTITY",
        )
    if qty > _MAX_QTY or qty != qty.quantize(_QTY_SCALE):
        raise ValidationDomainError(
            f"{label} exceeds Numeric(10, 3) precision or range.",
            code="INVALID_QUANTITY",
        )
    if pricing_unit == PricingUnit.UNIT and qty != qty.quantize(_UNIT_SCALE):
        raise ValidationDomainError(
            f"{label} for UNIT-priced products must be a whole number.",
            code="INVALID_QUANTITY",
        )
    return qty.quantize(_QTY_SCALE)


def _compute_receipt_hash(po_id: UUID, payload: GoodsReceiptCreateRequest) -> str:
    canonical = {
        "purchase_order_id": str(po_id),
        "notes": _clean_optional_text(payload.notes),
        "items": sorted(
            [
                {
                    "purchase_order_item_id": str(item.purchase_order_item_id),
                    "accepted_qty": str(item.accepted_qty.quantize(_QTY_SCALE)),
                    "damaged_qty": str(item.damaged_qty.quantize(_QTY_SCALE)),
                    "rejected_qty": str(item.rejected_qty.quantize(_QTY_SCALE)),
                    "note": _clean_optional_text(item.note),
                }
                for item in payload.items
            ],
            key=lambda row: str(row["purchase_order_item_id"]),
        ),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _to_supplier_summary(record: SupplierAggregatesRecord) -> SupplierSummaryResponse:
    s = record.supplier
    return SupplierSummaryResponse(
        id=s.id,
        code=s.code,
        name=s.name,
        contact_name=s.contact_name,
        email=s.email,
        phone=s.phone,
        lead_time_days=s.lead_time_days,
        is_active=s.is_active,
        notes=s.notes,
        mapped_product_count=record.mapped_product_count,
        open_po_count=record.open_po_count,
        created_at=s.created_at,
        updated_at=s.updated_at,
    )


def _to_supplier_product(record: SupplierProductJoinedRecord) -> SupplierProductResponse:
    m = record.mapping
    p = record.product
    inv = record.inventory
    on_hand = inv.on_hand_qty if inv is not None else _ZERO_QTY
    reserved = inv.reserved_qty if inv is not None else _ZERO_QTY
    available = max(_ZERO_QTY, (on_hand - reserved).quantize(_QTY_SCALE))
    threshold = inv.low_stock_threshold.quantize(_QTY_SCALE) if inv is not None else _ZERO_QTY
    return SupplierProductResponse(
        id=m.id,
        supplier_id=m.supplier_id,
        product_id=m.product_id,
        sku=p.sku,
        product_name=p.name,
        pricing_unit=PricingUnit(p.pricing_unit),
        unit_display_label=p.unit_display_label,
        is_product_active=p.is_active,
        available_qty=available,
        low_stock_threshold=threshold,
        supplier_sku=m.supplier_sku,
        unit_cost_excl_vat=quantize_eur(m.unit_cost_excl_vat),
        min_order_qty=m.min_order_qty.quantize(_QTY_SCALE),
        case_size=m.case_size.quantize(_QTY_SCALE) if m.case_size is not None else None,
        is_preferred=m.is_preferred,
        is_active=m.is_active,
        updated_at=m.updated_at,
    )


def _to_po_item_response(item: PurchaseOrderItemModel) -> PurchaseOrderItemResponse:
    ordered_qty = item.ordered_qty.quantize(_QTY_SCALE)
    accepted_qty = item.accepted_qty.quantize(_QTY_SCALE)
    unit_cost = quantize_eur(item.unit_cost_excl_vat_snapshot)
    return PurchaseOrderItemResponse(
        id=item.id,
        product_id=item.product_id,
        sku_snapshot=item.sku_snapshot,
        product_name_snapshot=item.product_name_snapshot,
        pricing_unit_snapshot=PricingUnit(item.pricing_unit_snapshot),
        unit_display_label_snapshot=item.unit_display_label_snapshot,
        supplier_sku_snapshot=item.supplier_sku_snapshot,
        unit_cost_excl_vat_snapshot=unit_cost,
        ordered_qty=ordered_qty,
        accepted_qty=accepted_qty,
        damaged_qty=item.damaged_qty.quantize(_QTY_SCALE),
        rejected_qty=item.rejected_qty.quantize(_QTY_SCALE),
        short_closed_qty=item.short_closed_qty.quantize(_QTY_SCALE),
        outstanding_qty=item.outstanding_qty.quantize(_QTY_SCALE),
        line_ordered_cost_excl_vat=quantize_eur(ordered_qty * unit_cost),
        line_accepted_cost_excl_vat=quantize_eur(accepted_qty * unit_cost),
    )


def _to_po_summary(record: PurchaseOrderSummaryRecord) -> PurchaseOrderSummaryResponse:
    po = record.po
    return PurchaseOrderSummaryResponse(
        id=po.id,
        po_number=po.po_number,
        supplier_id=po.supplier_id,
        supplier_code=record.supplier_code,
        supplier_name=record.supplier_name,
        status=PurchaseOrderStatus(po.status),
        expected_delivery_at=po.expected_delivery_at,
        line_count=record.line_count,
        total_ordered_qty=record.total_ordered_qty.quantize(_QTY_SCALE),
        total_accepted_qty=record.total_accepted_qty.quantize(_QTY_SCALE),
        total_damaged_qty=record.total_damaged_qty.quantize(_QTY_SCALE),
        total_rejected_qty=record.total_rejected_qty.quantize(_QTY_SCALE),
        total_short_closed_qty=record.total_short_closed_qty.quantize(_QTY_SCALE),
        total_outstanding_qty=record.total_outstanding_qty.quantize(_QTY_SCALE),
        total_ordered_cost_excl_vat=quantize_eur(record.total_ordered_cost_excl_vat),
        total_accepted_cost_excl_vat=quantize_eur(record.total_accepted_cost_excl_vat),
        submitted_at=po.submitted_at,
        received_at=po.received_at,
        closed_short_at=po.closed_short_at,
        created_at=po.created_at,
        updated_at=po.updated_at,
    )


class PurchasingService:
    """Application service for supplier management, purchase orders, and goods receiving."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        repo_factory: Callable[[Any], PurchasingRepository] = SqlAlchemyPurchasingRepository,
        inventory_repo_factory: Callable[
            [Any], InventoryRepository
        ] = SqlAlchemyInventoryRepository,
        audit_repo_factory: Callable[[Any], AuditLogRepository] = SqlAlchemyAuditLogRepository,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._inventory_repo_factory = inventory_repo_factory
        self._audit_repo_factory = audit_repo_factory
        self._clock = clock

    async def list_suppliers(
        self,
        *,
        q: str | None = None,
        active_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> SupplierListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_suppliers(
                q=q,
                active_only=active_only,
                limit=limit,
                offset=offset,
            )
            return SupplierListResponse(
                items=[_to_supplier_summary(row) for row in rows],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def get_supplier_detail(self, supplier_id: UUID) -> SupplierDetailResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            return await self._load_supplier_detail(repo, supplier_id)

    async def create_supplier(
        self,
        payload: SupplierCreateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> SupplierDetailResponse:
        normalized_code = payload.code.strip().upper()
        cleaned_name = payload.name.strip()
        if not normalized_code or not cleaned_name:
            raise ValidationDomainError(
                "Supplier code and name are required.",
                code="INVALID_SUPPLIER_FIELDS",
            )

        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            existing = await repo.get_supplier_by_code(normalized_code)
            if existing is not None:
                raise ConflictError(
                    f"Supplier code '{normalized_code}' already exists.",
                    code="DUPLICATE_SUPPLIER_CODE",
                )

            supplier = SupplierModel(
                id=uuid4(),
                code=normalized_code,
                name=cleaned_name,
                contact_name=_clean_optional_text(payload.contact_name),
                email=_clean_optional_text(payload.email),
                phone=_clean_optional_text(payload.phone),
                lead_time_days=payload.lead_time_days,
                is_active=payload.is_active,
                notes=_clean_optional_text(payload.notes),
                created_at=now,
                updated_at=now,
            )
            await repo.add_supplier(supplier)
            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="SUPPLIER_CREATED",
                    entity_type="supplier",
                    entity_id=supplier.id,
                    before_state=None,
                    after_state={
                        "code": supplier.code,
                        "name": supplier.name,
                        "lead_time_days": supplier.lead_time_days,
                        "is_active": supplier.is_active,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_supplier_detail(repo, supplier.id)
            await uow.commit()
            return detail

    async def update_supplier(
        self,
        supplier_id: UUID,
        payload: SupplierUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> SupplierDetailResponse:
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            supplier = await repo.get_supplier(supplier_id, for_update=True)
            if supplier is None:
                raise NotFoundError("Supplier not found.", code="SUPPLIER_NOT_FOUND")

            before_state = {
                "name": supplier.name,
                "contact_name": supplier.contact_name,
                "email": supplier.email,
                "phone": supplier.phone,
                "lead_time_days": supplier.lead_time_days,
                "is_active": supplier.is_active,
                "notes": supplier.notes,
            }

            if payload.name is not None:
                trimmed_name = payload.name.strip()
                if len(trimmed_name) < 2:
                    raise ValidationDomainError(
                        "Supplier name must contain at least 2 characters.",
                        code="INVALID_SUPPLIER_FIELDS",
                    )
                supplier.name = trimmed_name
            if "contact_name" in payload.model_fields_set:
                supplier.contact_name = _clean_optional_text(payload.contact_name)
            if "email" in payload.model_fields_set:
                supplier.email = _clean_optional_text(payload.email)
            if "phone" in payload.model_fields_set:
                supplier.phone = _clean_optional_text(payload.phone)
            if payload.lead_time_days is not None:
                supplier.lead_time_days = payload.lead_time_days
            if payload.is_active is not None:
                supplier.is_active = payload.is_active
            if "notes" in payload.model_fields_set:
                supplier.notes = _clean_optional_text(payload.notes)
            supplier.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="SUPPLIER_UPDATED",
                    entity_type="supplier",
                    entity_id=supplier.id,
                    before_state=before_state,
                    after_state={
                        "name": supplier.name,
                        "contact_name": supplier.contact_name,
                        "email": supplier.email,
                        "phone": supplier.phone,
                        "lead_time_days": supplier.lead_time_days,
                        "is_active": supplier.is_active,
                        "notes": supplier.notes,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_supplier_detail(repo, supplier.id)
            await uow.commit()
            return detail

    async def upsert_supplier_product(
        self,
        supplier_id: UUID,
        payload: SupplierProductUpsertRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> SupplierDetailResponse:
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            supplier = await repo.get_supplier(supplier_id, for_update=True)
            if supplier is None:
                raise NotFoundError("Supplier not found.", code="SUPPLIER_NOT_FOUND")

            products = await repo.list_products_by_ids([payload.product_id])
            product = products.get(payload.product_id)
            if product is None:
                raise NotFoundError("Product not found.", code="PRODUCT_NOT_FOUND")

            pricing_unit = PricingUnit(product.pricing_unit)
            min_order_qty = _validate_qty(
                payload.min_order_qty,
                pricing_unit,
                label="Minimum order quantity",
            )
            case_size = (
                _validate_qty(payload.case_size, pricing_unit, label="Case size")
                if payload.case_size is not None
                else None
            )
            unit_cost = quantize_eur(payload.unit_cost_excl_vat)

            existing = await repo.get_supplier_product(
                supplier_id, payload.product_id, for_update=True
            )
            before_state = (
                {
                    "unit_cost_excl_vat": str(existing.unit_cost_excl_vat),
                    "min_order_qty": str(existing.min_order_qty),
                    "is_active": existing.is_active,
                }
                if existing is not None
                else None
            )

            if existing is None:
                mapping = SupplierProductModel(
                    id=uuid4(),
                    supplier_id=supplier_id,
                    product_id=payload.product_id,
                    supplier_sku=_clean_optional_text(payload.supplier_sku),
                    unit_cost_excl_vat=unit_cost,
                    min_order_qty=min_order_qty,
                    case_size=case_size,
                    is_preferred=payload.is_preferred,
                    is_active=payload.is_active,
                    created_at=now,
                    updated_at=now,
                )
                await repo.add_supplier_product(mapping)
            else:
                existing.supplier_sku = _clean_optional_text(payload.supplier_sku)
                existing.unit_cost_excl_vat = unit_cost
                existing.min_order_qty = min_order_qty
                existing.case_size = case_size
                existing.is_preferred = payload.is_preferred
                existing.is_active = payload.is_active
                existing.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="SUPPLIER_PRODUCT_UPSERTED",
                    entity_type="supplier",
                    entity_id=supplier_id,
                    before_state=before_state,
                    after_state={
                        "product_id": str(payload.product_id),
                        "sku": product.sku,
                        "unit_cost_excl_vat": str(unit_cost),
                        "min_order_qty": str(min_order_qty),
                        "is_preferred": payload.is_preferred,
                        "is_active": payload.is_active,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_supplier_detail(repo, supplier_id)
            await uow.commit()
            return detail

    async def delete_supplier_product(
        self,
        supplier_id: UUID,
        product_id: UUID,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> SupplierDetailResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            supplier = await repo.get_supplier(supplier_id, for_update=True)
            if supplier is None:
                raise NotFoundError("Supplier not found.", code="SUPPLIER_NOT_FOUND")

            deleted = await repo.delete_supplier_product(supplier_id, product_id)
            if not deleted:
                raise NotFoundError(
                    "Supplier-product mapping not found.",
                    code="SUPPLIER_PRODUCT_NOT_FOUND",
                )

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="SUPPLIER_PRODUCT_REMOVED",
                    entity_type="supplier",
                    entity_id=supplier_id,
                    before_state={"product_id": str(product_id)},
                    after_state=None,
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_supplier_detail(repo, supplier_id)
            await uow.commit()
            return detail

    async def list_purchase_orders(
        self,
        *,
        status_filter: PurchaseOrderStatus | None = None,
        supplier_id: UUID | None = None,
        q: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> PurchaseOrderListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_purchase_orders(
                status_filter=status_filter,
                supplier_id=supplier_id,
                q=q,
                limit=limit,
                offset=offset,
            )
            return PurchaseOrderListResponse(
                items=[_to_po_summary(row) for row in rows],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def get_purchase_order_detail(self, po_id: UUID) -> PurchaseOrderDetailResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            return await self._load_po_detail(repo, po_id)

    async def create_purchase_order(
        self,
        payload: PurchaseOrderCreateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> PurchaseOrderDetailResponse:
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            supplier = await repo.get_supplier(payload.supplier_id, for_update=True)
            if supplier is None:
                raise NotFoundError("Supplier not found.", code="SUPPLIER_NOT_FOUND")
            if not supplier.is_active:
                raise ConflictError(
                    "Cannot create a purchase order for an inactive supplier.",
                    code="SUPPLIER_INACTIVE",
                )

            po = PurchaseOrderModel(
                id=uuid4(),
                po_number=_generate_doc_number("PO", now),
                supplier_id=supplier.id,
                status=PurchaseOrderStatus.DRAFT.value,
                expected_delivery_at=payload.expected_delivery_at,
                notes=_clean_optional_text(payload.notes),
                created_by_user_id=actor_user_id,
                version=1,
                created_at=now,
                updated_at=now,
            )
            await repo.add_purchase_order(po)
            await self._create_po_lines(repo, po.id, supplier.id, payload.items)

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PURCHASE_ORDER_CREATED",
                    entity_type="purchase_order",
                    entity_id=po.id,
                    before_state=None,
                    after_state={
                        "po_number": po.po_number,
                        "supplier_id": str(supplier.id),
                        "status": po.status,
                        "line_count": len(payload.items),
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_po_detail(repo, po.id)
            await uow.commit()
            return detail

    async def draft_purchase_order_from_low_stock(
        self,
        payload: DraftPurchaseOrderFromLowStockRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> PurchaseOrderDetailResponse:
        now = self._clock()
        explicit_qty_map: dict[UUID, Decimal | None] = {}
        requested_product_ids: list[UUID] | None = None
        if payload.items:
            seen_ids: set[UUID] = set()
            requested_product_ids = []
            for entry in payload.items:
                if entry.product_id in seen_ids:
                    raise ValidationDomainError(
                        "Duplicate product_id in low-stock draft request.",
                        code="DUPLICATE_PO_PRODUCT",
                    )
                seen_ids.add(entry.product_id)
                requested_product_ids.append(entry.product_id)
                explicit_qty_map[entry.product_id] = entry.ordered_qty

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            supplier = await repo.get_supplier(payload.supplier_id, for_update=True)
            if supplier is None:
                raise NotFoundError("Supplier not found.", code="SUPPLIER_NOT_FOUND")
            if not supplier.is_active:
                raise ConflictError(
                    "Cannot draft a purchase order for an inactive supplier.",
                    code="SUPPLIER_INACTIVE",
                )

            candidates = await repo.list_low_stock_supplier_candidates(
                supplier.id,
                product_ids=requested_product_ids,
            )
            if not candidates:
                raise ValidationDomainError(
                    "No eligible active low-stock products are mapped to this supplier.",
                    code="NO_LOW_STOCK_ITEMS_FOR_SUPPLIER",
                )
            if requested_product_ids and len(candidates) != len(requested_product_ids):
                found_ids = {c.product.id for c in candidates}
                missing = [str(pid) for pid in requested_product_ids if pid not in found_ids]
                raise ValidationDomainError(
                    "One or more selected products are inactive or not mapped to this supplier.",
                    code="SUPPLIER_PRODUCT_NOT_MAPPED",
                    details=[{"missing_product_ids": missing}],
                )

            line_inputs: list[PurchaseOrderLineInput] = []
            for candidate in candidates:
                inv = candidate.inventory
                available = (
                    max(_ZERO_QTY, (inv.on_hand_qty - inv.reserved_qty).quantize(_QTY_SCALE))
                    if inv is not None
                    else _ZERO_QTY
                )
                threshold = inv.low_stock_threshold if inv is not None else _ZERO_QTY
                shortfall = max(_ZERO_QTY, (threshold - available).quantize(_QTY_SCALE))
                explicit_qty = explicit_qty_map.get(candidate.product.id)
                raw_qty = (
                    explicit_qty
                    if explicit_qty is not None
                    else max(shortfall, candidate.mapping.min_order_qty)
                )
                if raw_qty <= _ZERO_QTY:
                    raw_qty = candidate.mapping.min_order_qty
                if PricingUnit(candidate.product.pricing_unit) == PricingUnit.UNIT:
                    raw_qty = Decimal(math.ceil(raw_qty))
                line_inputs.append(
                    PurchaseOrderLineInput(
                        product_id=candidate.product.id,
                        ordered_qty=raw_qty,
                        unit_cost_excl_vat_override=None,
                    )
                )

            po = PurchaseOrderModel(
                id=uuid4(),
                po_number=_generate_doc_number("PO", now),
                supplier_id=supplier.id,
                status=PurchaseOrderStatus.DRAFT.value,
                expected_delivery_at=payload.expected_delivery_at,
                notes=_clean_optional_text(payload.notes)
                or "Draft generated from low-stock replenishment report (requires manager review).",
                created_by_user_id=actor_user_id,
                version=1,
                created_at=now,
                updated_at=now,
            )
            await repo.add_purchase_order(po)
            await self._create_po_lines(repo, po.id, supplier.id, line_inputs)

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PURCHASE_ORDER_DRAFTED_FROM_LOW_STOCK",
                    entity_type="purchase_order",
                    entity_id=po.id,
                    before_state=None,
                    after_state={
                        "po_number": po.po_number,
                        "supplier_id": str(supplier.id),
                        "status": po.status,
                        "line_count": len(line_inputs),
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_po_detail(repo, po.id)
            await uow.commit()
            return detail

    async def update_draft_purchase_order(
        self,
        po_id: UUID,
        payload: PurchaseOrderUpdateRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> PurchaseOrderDetailResponse:
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            po = await repo.get_purchase_order(po_id, for_update=True)
            if po is None:
                raise NotFoundError("Purchase order not found.", code="PURCHASE_ORDER_NOT_FOUND")
            if po.status != PurchaseOrderStatus.DRAFT.value:
                raise ConflictError(
                    "Only DRAFT purchase orders can be edited.",
                    code="INVALID_PO_STATUS",
                )

            before_state = {
                "expected_delivery_at": po.expected_delivery_at.isoformat()
                if po.expected_delivery_at
                else None,
                "notes": po.notes,
                "version": po.version,
            }

            if "expected_delivery_at" in payload.model_fields_set:
                po.expected_delivery_at = payload.expected_delivery_at
            if "notes" in payload.model_fields_set:
                po.notes = _clean_optional_text(payload.notes)
            if payload.items is not None:
                await repo.delete_purchase_order_items(po.id)
                await self._create_po_lines(repo, po.id, po.supplier_id, payload.items)

            po.version += 1
            po.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PURCHASE_ORDER_UPDATED",
                    entity_type="purchase_order",
                    entity_id=po.id,
                    before_state=before_state,
                    after_state={
                        "expected_delivery_at": po.expected_delivery_at.isoformat()
                        if po.expected_delivery_at
                        else None,
                        "notes": po.notes,
                        "version": po.version,
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_po_detail(repo, po.id)
            await uow.commit()
            return detail

    async def submit_purchase_order(
        self,
        po_id: UUID,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> PurchaseOrderDetailResponse:
        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            po = await repo.get_purchase_order(po_id, for_update=True)
            if po is None:
                raise NotFoundError("Purchase order not found.", code="PURCHASE_ORDER_NOT_FOUND")
            if po.status != PurchaseOrderStatus.DRAFT.value:
                raise ConflictError(
                    "Only DRAFT purchase orders can be submitted.",
                    code="INVALID_PO_STATUS",
                )

            supplier = await repo.get_supplier(po.supplier_id)
            if supplier is None or not supplier.is_active:
                raise ConflictError(
                    "Cannot submit a purchase order for an inactive supplier.",
                    code="SUPPLIER_INACTIVE",
                )

            items = await repo.list_purchase_order_items(po.id)
            if not items:
                raise ValidationDomainError(
                    "Purchase order must contain at least one line item before submission.",
                    code="EMPTY_PURCHASE_ORDER",
                )

            po.status = PurchaseOrderStatus.SUBMITTED.value
            po.submitted_by_user_id = actor_user_id
            po.submitted_at = now
            po.version += 1
            po.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PURCHASE_ORDER_SUBMITTED",
                    entity_type="purchase_order",
                    entity_id=po.id,
                    before_state={"status": PurchaseOrderStatus.DRAFT.value},
                    after_state={"status": po.status, "submitted_at": now.isoformat()},
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_po_detail(repo, po.id)
            await uow.commit()
            return detail

    async def cancel_purchase_order(
        self,
        po_id: UUID,
        payload: PurchaseOrderCancelRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> PurchaseOrderDetailResponse:
        reason = payload.reason.strip()
        if len(reason) < 3:
            raise ValidationDomainError(
                "Cancellation reason must be at least 3 characters.",
                code="INVALID_CANCELLATION_REASON",
            )

        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            po = await repo.get_purchase_order(po_id, for_update=True)
            if po is None:
                raise NotFoundError("Purchase order not found.", code="PURCHASE_ORDER_NOT_FOUND")
            if po.status not in {
                PurchaseOrderStatus.DRAFT.value,
                PurchaseOrderStatus.SUBMITTED.value,
            }:
                raise ConflictError(
                    "Only DRAFT or unreceived SUBMITTED purchase orders can be cancelled.",
                    code="INVALID_PO_STATUS",
                )

            previous_status = po.status
            po.status = PurchaseOrderStatus.CANCELLED.value
            po.cancelled_by_user_id = actor_user_id
            po.cancelled_at = now
            po.cancellation_reason = reason
            po.version += 1
            po.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PURCHASE_ORDER_CANCELLED",
                    entity_type="purchase_order",
                    entity_id=po.id,
                    before_state={"status": previous_status},
                    after_state={"status": po.status, "reason": reason},
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_po_detail(repo, po.id)
            await uow.commit()
            return detail

    async def receive_purchase_order(
        self,
        po_id: UUID,
        payload: GoodsReceiptCreateRequest,
        *,
        idempotency_key: str | None,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> GoodsReceiptResultResponse:
        cleaned_key = idempotency_key.strip() if idempotency_key else ""
        if not cleaned_key:
            raise ValidationDomainError(
                "Idempotency-Key header is required when recording a goods receipt.",
                code="MISSING_IDEMPOTENCY_KEY",
            )

        seen_po_item_ids: set[UUID] = set()
        for line in payload.items:
            if line.purchase_order_item_id in seen_po_item_ids:
                raise ValidationDomainError(
                    "Duplicate purchase_order_item_id in goods receipt payload.",
                    code="DUPLICATE_RECEIPT_LINE",
                )
            seen_po_item_ids.add(line.purchase_order_item_id)

        request_hash = _compute_receipt_hash(po_id, payload)
        now = self._clock()

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            inv_repo = self._inventory_repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            # Lock PO first to serialize concurrent receiving attempts.
            po = await repo.get_purchase_order(po_id, for_update=True)
            if po is None:
                raise NotFoundError("Purchase order not found.", code="PURCHASE_ORDER_NOT_FOUND")

            existing_receipt = await repo.get_receipt_by_idempotency(po.id, cleaned_key)
            if existing_receipt is not None:
                if existing_receipt.request_hash != request_hash:
                    raise ConflictError(
                        "Idempotency-Key was already used with different receipt quantities.",
                        code="IDEMPOTENCY_CONFLICT",
                    )
                detail = await self._load_po_detail(repo, po.id)
                matched_receipt = next(
                    (r for r in detail.receipts if r.id == existing_receipt.id),
                    detail.receipts[0],
                )
                return GoodsReceiptResultResponse(
                    replayed=True,
                    receipt=matched_receipt,
                    purchase_order=detail,
                )

            if po.status not in {
                PurchaseOrderStatus.SUBMITTED.value,
                PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
            }:
                raise ConflictError(
                    "Goods can only be received on SUBMITTED or PARTIALLY_RECEIVED POs.",
                    code="INVALID_PO_STATUS",
                )

            po_items = await repo.list_purchase_order_items(po.id, for_update=True)
            po_items_by_id = {item.id: item for item in po_items}

            validated_lines: list[
                tuple[PurchaseOrderItemModel, Decimal, Decimal, Decimal, str | None]
            ] = []
            for entry in payload.items:
                po_item = po_items_by_id.get(entry.purchase_order_item_id)
                if po_item is None:
                    raise NotFoundError(
                        f"PO line '{entry.purchase_order_item_id}' not found on this PO.",
                        code="PO_ITEM_NOT_FOUND",
                    )
                unit = PricingUnit(po_item.pricing_unit_snapshot)
                accepted = _validate_qty(
                    entry.accepted_qty, unit, label="Accepted quantity", allow_zero=True
                )
                damaged = _validate_qty(
                    entry.damaged_qty, unit, label="Damaged quantity", allow_zero=True
                )
                rejected = _validate_qty(
                    entry.rejected_qty, unit, label="Rejected quantity", allow_zero=True
                )
                if accepted + damaged + rejected <= _ZERO_QTY:
                    raise ValidationDomainError(
                        f"Line '{po_item.sku_snapshot}' must record accepted, damaged, "
                        "or rejected qty > 0.",
                        code="EMPTY_RECEIPT_LINE",
                    )
                if accepted > po_item.outstanding_qty:
                    raise ConflictError(
                        f"Accepted qty ({accepted}) exceeds outstanding "
                        f"({po_item.outstanding_qty}) for SKU '{po_item.sku_snapshot}'.",
                        code="EXCEEDS_OUTSTANDING_QTY",
                        details=[
                            {
                                "sku": po_item.sku_snapshot,
                                "accepted_qty": str(accepted),
                                "outstanding_qty": str(po_item.outstanding_qty),
                            }
                        ],
                    )
                validated_lines.append(
                    (po_item, accepted, damaged, rejected, _clean_optional_text(entry.note))
                )

            # Lock inventory rows deterministically (product_id ASC) for accepted quantities.
            accepted_product_ids = sorted(
                {
                    po_item.product_id
                    for po_item, accepted, _, _, _ in validated_lines
                    if accepted > _ZERO_QTY
                }
            )
            locked_inventory = await inv_repo.lock_inventory_items_ordered(accepted_product_ids)
            if len(locked_inventory) != len(accepted_product_ids):
                missing_pids = [
                    str(pid) for pid in accepted_product_ids if pid not in locked_inventory
                ]
                raise NotFoundError(
                    "Inventory record missing for received product.",
                    code="INVENTORY_ITEM_NOT_FOUND",
                    details=[{"missing_product_ids": missing_pids}],
                )

            receipt = GoodsReceiptModel(
                id=uuid4(),
                receipt_number=_generate_doc_number("GRN", now),
                purchase_order_id=po.id,
                idempotency_key=cleaned_key,
                request_hash=request_hash,
                received_by_user_id=actor_user_id,
                notes=_clean_optional_text(payload.notes),
                received_at=now,
            )
            await repo.add_goods_receipt(receipt)

            previous_status = po.status
            total_accepted_this_receipt = _ZERO_QTY
            total_damaged_this_receipt = _ZERO_QTY
            total_rejected_this_receipt = _ZERO_QTY

            for po_item, accepted, damaged, rejected, line_note in sorted(
                validated_lines, key=lambda tup: tup[0].product_id
            ):
                await repo.add_goods_receipt_item(
                    GoodsReceiptItemModel(
                        id=uuid4(),
                        goods_receipt_id=receipt.id,
                        purchase_order_item_id=po_item.id,
                        product_id=po_item.product_id,
                        accepted_qty=accepted,
                        damaged_qty=damaged,
                        rejected_qty=rejected,
                        note=line_note,
                    )
                )

                po_item.damaged_qty = (po_item.damaged_qty + damaged).quantize(_QTY_SCALE)
                po_item.rejected_qty = (po_item.rejected_qty + rejected).quantize(_QTY_SCALE)
                total_damaged_this_receipt += damaged
                total_rejected_this_receipt += rejected

                if accepted > _ZERO_QTY:
                    po_item.accepted_qty = (po_item.accepted_qty + accepted).quantize(_QTY_SCALE)
                    po_item.outstanding_qty = (po_item.outstanding_qty - accepted).quantize(
                        _QTY_SCALE
                    )
                    total_accepted_this_receipt += accepted

                    inventory = locked_inventory[po_item.product_id]
                    inventory.on_hand_qty = (inventory.on_hand_qty + accepted).quantize(_QTY_SCALE)
                    inventory.version += 1
                    inventory.updated_at = now

                    movement_note = f"PO {po.po_number} · GRN {receipt.receipt_number}"
                    if line_note:
                        movement_note = f"{movement_note}: {line_note}"[:300]

                    await inv_repo.add_movement(
                        InventoryMovementModel(
                            id=uuid4(),
                            product_id=po_item.product_id,
                            delta_qty=accepted,
                            reason=InventoryMovementReason.RESTOCK.value,
                            reference_id=receipt.id,
                            note=movement_note,
                            actor_user_id=actor_user_id,
                            created_at=now,
                        )
                    )

            remaining_outstanding = sum((item.outstanding_qty for item in po_items), _ZERO_QTY)
            if remaining_outstanding == _ZERO_QTY:
                po.status = PurchaseOrderStatus.RECEIVED.value
                po.received_at = now
            else:
                po.status = PurchaseOrderStatus.PARTIALLY_RECEIVED.value
            po.version += 1
            po.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PURCHASE_ORDER_GOODS_RECEIVED",
                    entity_type="purchase_order",
                    entity_id=po.id,
                    before_state={"status": previous_status},
                    after_state={
                        "status": po.status,
                        "receipt_id": str(receipt.id),
                        "receipt_number": receipt.receipt_number,
                        "accepted_qty": str(total_accepted_this_receipt.quantize(_QTY_SCALE)),
                        "damaged_qty": str(total_damaged_this_receipt.quantize(_QTY_SCALE)),
                        "rejected_qty": str(total_rejected_this_receipt.quantize(_QTY_SCALE)),
                        "remaining_outstanding_qty": str(
                            remaining_outstanding.quantize(_QTY_SCALE)
                        ),
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_po_detail(repo, po.id)
            created_receipt = next(r for r in detail.receipts if r.id == receipt.id)
            await uow.commit()
            return GoodsReceiptResultResponse(
                replayed=False,
                receipt=created_receipt,
                purchase_order=detail,
            )

    async def close_short_purchase_order(
        self,
        po_id: UUID,
        payload: PurchaseOrderCloseShortRequest,
        *,
        actor_user_id: UUID,
        actor_role: UserRole,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> PurchaseOrderDetailResponse:
        reason = payload.reason.strip()
        if len(reason) < 3:
            raise ValidationDomainError(
                "Short-closure reason must be at least 3 characters.",
                code="INVALID_CLOSE_SHORT_REASON",
            )

        now = self._clock()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            audit_repo = self._audit_repo_factory(uow.session)

            po = await repo.get_purchase_order(po_id, for_update=True)
            if po is None:
                raise NotFoundError("Purchase order not found.", code="PURCHASE_ORDER_NOT_FOUND")
            if po.status != PurchaseOrderStatus.PARTIALLY_RECEIVED.value:
                raise ConflictError(
                    "Only PARTIALLY_RECEIVED purchase orders can be closed short.",
                    code="INVALID_PO_STATUS",
                )

            po_items = await repo.list_purchase_order_items(po.id, for_update=True)
            closed_total = _ZERO_QTY
            for item in po_items:
                if item.outstanding_qty > _ZERO_QTY:
                    item.short_closed_qty = (item.short_closed_qty + item.outstanding_qty).quantize(
                        _QTY_SCALE
                    )
                    closed_total += item.outstanding_qty
                    item.outstanding_qty = _ZERO_QTY

            if closed_total <= _ZERO_QTY:
                raise ConflictError(
                    "Purchase order has no outstanding quantity left to close short.",
                    code="NO_OUTSTANDING_QTY",
                )

            po.status = PurchaseOrderStatus.RECEIVED.value
            po.closed_short_by_user_id = actor_user_id
            po.closed_short_at = now
            po.closed_short_reason = reason
            po.received_at = now
            po.version += 1
            po.updated_at = now

            await audit_repo.add_entry(
                AuditLogModel(
                    actor_user_id=actor_user_id,
                    actor_role=actor_role.value,
                    action="PURCHASE_ORDER_CLOSED_SHORT",
                    entity_type="purchase_order",
                    entity_id=po.id,
                    before_state={"status": PurchaseOrderStatus.PARTIALLY_RECEIVED.value},
                    after_state={
                        "status": po.status,
                        "short_closed_qty": str(closed_total.quantize(_QTY_SCALE)),
                        "reason": reason,
                        "closed_short_at": now.isoformat(),
                    },
                    ip_address=normalize_ip_for_inet(ip_address),
                    request_id=request_id,
                )
            )
            detail = await self._load_po_detail(repo, po.id)
            await uow.commit()
            return detail

    async def _create_po_lines(
        self,
        repo: PurchasingRepository,
        po_id: UUID,
        supplier_id: UUID,
        lines: list[PurchaseOrderLineInput],
    ) -> None:
        seen_products: set[UUID] = set()
        product_ids: list[UUID] = []
        for line in lines:
            if line.product_id in seen_products:
                raise ValidationDomainError(
                    "Duplicate product_id in purchase order lines.",
                    code="DUPLICATE_PO_PRODUCT",
                )
            seen_products.add(line.product_id)
            product_ids.append(line.product_id)

        products_by_id = await repo.list_products_by_ids(product_ids)
        mappings_by_product = await repo.list_supplier_products_by_ids(supplier_id, product_ids)

        for line in sorted(lines, key=lambda entry: entry.product_id):
            product: ProductModel | None = products_by_id.get(line.product_id)
            if product is None:
                raise NotFoundError(
                    f"Product '{line.product_id}' not found.",
                    code="PRODUCT_NOT_FOUND",
                )
            pricing_unit = PricingUnit(product.pricing_unit)
            ordered_qty = _validate_qty(
                line.ordered_qty,
                pricing_unit,
                label=f"Ordered quantity for {product.sku}",
            )
            mapping = mappings_by_product.get(line.product_id)

            if line.unit_cost_excl_vat_override is not None:
                unit_cost = quantize_eur(line.unit_cost_excl_vat_override)
            elif mapping is not None and mapping.is_active:
                unit_cost = quantize_eur(mapping.unit_cost_excl_vat)
            else:
                raise ValidationDomainError(
                    f"Product '{product.sku}' is not mapped to this supplier with an active cost; "
                    "provide an explicit unit cost override or map it first.",
                    code="SUPPLIER_PRODUCT_NOT_MAPPED",
                )

            await repo.add_purchase_order_item(
                PurchaseOrderItemModel(
                    id=uuid4(),
                    purchase_order_id=po_id,
                    product_id=product.id,
                    sku_snapshot=product.sku,
                    product_name_snapshot=product.name,
                    pricing_unit_snapshot=pricing_unit.value,
                    unit_display_label_snapshot=product.unit_display_label,
                    supplier_sku_snapshot=mapping.supplier_sku if mapping is not None else None,
                    unit_cost_excl_vat_snapshot=unit_cost,
                    ordered_qty=ordered_qty,
                    accepted_qty=_ZERO_QTY,
                    damaged_qty=_ZERO_QTY,
                    rejected_qty=_ZERO_QTY,
                    short_closed_qty=_ZERO_QTY,
                    outstanding_qty=ordered_qty,
                )
            )

    async def _load_supplier_detail(
        self,
        repo: PurchasingRepository,
        supplier_id: UUID,
    ) -> SupplierDetailResponse:
        supplier = await repo.get_supplier(supplier_id)
        if supplier is None:
            raise NotFoundError("Supplier not found.", code="SUPPLIER_NOT_FOUND")
        mapped_count, open_po_count = await repo.get_supplier_counts(supplier.id)
        products = await repo.list_supplier_products(supplier.id)
        return SupplierDetailResponse(
            id=supplier.id,
            code=supplier.code,
            name=supplier.name,
            contact_name=supplier.contact_name,
            email=supplier.email,
            phone=supplier.phone,
            lead_time_days=supplier.lead_time_days,
            is_active=supplier.is_active,
            notes=supplier.notes,
            mapped_product_count=mapped_count,
            open_po_count=open_po_count,
            created_at=supplier.created_at,
            updated_at=supplier.updated_at,
            products=[_to_supplier_product(row) for row in products],
        )

    async def _load_po_detail(
        self,
        repo: PurchasingRepository,
        po_id: UUID,
    ) -> PurchaseOrderDetailResponse:
        po = await repo.get_purchase_order(po_id)
        if po is None:
            raise NotFoundError("Purchase order not found.", code="PURCHASE_ORDER_NOT_FOUND")
        supplier = await repo.get_supplier(po.supplier_id)
        if supplier is None:
            raise NotFoundError("Supplier not found.", code="SUPPLIER_NOT_FOUND")

        po_items = await repo.list_purchase_order_items(po.id)
        po_items_by_id = {item.id: item for item in po_items}

        receipts_with_email = await repo.list_receipts_for_po(po.id)
        receipt_ids = [r.id for r, _ in receipts_with_email]
        receipt_items = await repo.list_receipt_items_for_po(receipt_ids)
        items_by_receipt: dict[UUID, list[GoodsReceiptItemResponse]] = {}
        for r_item in receipt_items:
            po_line = po_items_by_id.get(r_item.purchase_order_item_id)
            items_by_receipt.setdefault(r_item.goods_receipt_id, []).append(
                GoodsReceiptItemResponse(
                    id=r_item.id,
                    purchase_order_item_id=r_item.purchase_order_item_id,
                    product_id=r_item.product_id,
                    sku_snapshot=po_line.sku_snapshot if po_line else "",
                    product_name_snapshot=po_line.product_name_snapshot if po_line else "",
                    accepted_qty=r_item.accepted_qty.quantize(_QTY_SCALE),
                    damaged_qty=r_item.damaged_qty.quantize(_QTY_SCALE),
                    rejected_qty=r_item.rejected_qty.quantize(_QTY_SCALE),
                    note=r_item.note,
                )
            )

        closed_short_email: str | None = None
        if po.closed_short_by_user_id is not None:
            emails = await repo.get_user_emails([po.closed_short_by_user_id])
            closed_short_email = emails.get(po.closed_short_by_user_id)

        item_responses = [_to_po_item_response(item) for item in po_items]
        total_ordered = sum((i.ordered_qty for i in item_responses), _ZERO_QTY).quantize(_QTY_SCALE)
        total_accepted = sum((i.accepted_qty for i in item_responses), _ZERO_QTY).quantize(
            _QTY_SCALE
        )
        total_damaged = sum((i.damaged_qty for i in item_responses), _ZERO_QTY).quantize(_QTY_SCALE)
        total_rejected = sum((i.rejected_qty for i in item_responses), _ZERO_QTY).quantize(
            _QTY_SCALE
        )
        total_short_closed = sum((i.short_closed_qty for i in item_responses), _ZERO_QTY).quantize(
            _QTY_SCALE
        )
        total_outstanding = sum((i.outstanding_qty for i in item_responses), _ZERO_QTY).quantize(
            _QTY_SCALE
        )
        total_ordered_cost = quantize_eur(
            sum((i.line_ordered_cost_excl_vat for i in item_responses), ZERO_EUR)
        )
        total_accepted_cost = quantize_eur(
            sum((i.line_accepted_cost_excl_vat for i in item_responses), ZERO_EUR)
        )

        return PurchaseOrderDetailResponse(
            id=po.id,
            po_number=po.po_number,
            supplier_id=po.supplier_id,
            supplier_code=supplier.code,
            supplier_name=supplier.name,
            status=PurchaseOrderStatus(po.status),
            expected_delivery_at=po.expected_delivery_at,
            line_count=len(item_responses),
            total_ordered_qty=total_ordered,
            total_accepted_qty=total_accepted,
            total_damaged_qty=total_damaged,
            total_rejected_qty=total_rejected,
            total_short_closed_qty=total_short_closed,
            total_outstanding_qty=total_outstanding,
            total_ordered_cost_excl_vat=total_ordered_cost,
            total_accepted_cost_excl_vat=total_accepted_cost,
            submitted_at=po.submitted_at,
            received_at=po.received_at,
            closed_short_at=po.closed_short_at,
            created_at=po.created_at,
            updated_at=po.updated_at,
            notes=po.notes,
            created_by_user_id=po.created_by_user_id,
            submitted_by_user_id=po.submitted_by_user_id,
            cancelled_by_user_id=po.cancelled_by_user_id,
            cancelled_at=po.cancelled_at,
            cancellation_reason=po.cancellation_reason,
            closed_short_by_user_id=po.closed_short_by_user_id,
            closed_short_by_email=closed_short_email,
            closed_short_reason=po.closed_short_reason,
            version=po.version,
            items=item_responses,
            receipts=[
                GoodsReceiptResponse(
                    id=receipt.id,
                    receipt_number=receipt.receipt_number,
                    purchase_order_id=receipt.purchase_order_id,
                    received_by_user_id=receipt.received_by_user_id,
                    received_by_email=email,
                    notes=receipt.notes,
                    received_at=receipt.received_at,
                    items=items_by_receipt.get(receipt.id, []),
                )
                for receipt, email in receipts_with_email
            ],
        )
