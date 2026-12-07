from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import ConflictError, ValidationDomainError
from app.core.security import UserRole
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.inventory.models import (
    InventoryItemModel,
    InventoryMovementModel,
    InventoryMovementReason,
)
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
    SupplierAggregatesRecord,
    SupplierProductJoinedRecord,
)
from app.modules.purchasing.schemas import (
    DraftPurchaseOrderFromLowStockItemInput,
    DraftPurchaseOrderFromLowStockRequest,
    GoodsReceiptCreateRequest,
    GoodsReceiptLineInput,
    PurchaseOrderCancelRequest,
    PurchaseOrderCloseShortRequest,
    PurchaseOrderCreateRequest,
    PurchaseOrderLineInput,
    PurchaseOrderUpdateRequest,
    SupplierCreateRequest,
    SupplierProductUpsertRequest,
    SupplierUpdateRequest,
)
from app.modules.purchasing.service import PurchasingService


@dataclass
class _MemoryPurchasingState:
    now: datetime = field(default_factory=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC))
    users: dict[UUID, str] = field(default_factory=dict)
    products: dict[UUID, ProductModel] = field(default_factory=dict)
    inventory: dict[UUID, InventoryItemModel] = field(default_factory=dict)
    movements: list[InventoryMovementModel] = field(default_factory=list)
    suppliers: dict[UUID, SupplierModel] = field(default_factory=dict)
    supplier_products: dict[tuple[UUID, UUID], SupplierProductModel] = field(default_factory=dict)
    purchase_orders: dict[UUID, PurchaseOrderModel] = field(default_factory=dict)
    po_items: dict[UUID, PurchaseOrderItemModel] = field(default_factory=dict)
    receipts: dict[UUID, GoodsReceiptModel] = field(default_factory=dict)
    receipt_items: list[GoodsReceiptItemModel] = field(default_factory=list)
    audit_logs: list[AuditLogModel] = field(default_factory=list)


class _FakeUoW:
    def __init__(self, state: _MemoryPurchasingState | None = None) -> None:
        self.session = state
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self) -> "_FakeUoW":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if exc_type is not None:
            await self.rollback()

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _MemoryPurchasingRepo:
    def __init__(self, state: _MemoryPurchasingState) -> None:
        self._state = state

    async def list_suppliers(
        self,
        *,
        q: str | None,
        active_only: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[SupplierAggregatesRecord], int]:
        items = list(self._state.suppliers.values())
        if q:
            needle = q.strip().lower()
            items = [
                s
                for s in items
                if needle in s.code.lower()
                or needle in s.name.lower()
                or (s.contact_name and needle in s.contact_name.lower())
            ]
        if active_only:
            items = [s for s in items if s.is_active]
        items.sort(key=lambda s: (not s.is_active, s.name))
        total = len(items)
        page = items[offset : offset + limit]
        records: list[SupplierAggregatesRecord] = []
        for s in page:
            mapped, open_pos = await self.get_supplier_counts(s.id)
            records.append(SupplierAggregatesRecord(s, mapped, open_pos))
        return records, total

    async def get_supplier(
        self,
        supplier_id: UUID,
        *,
        for_update: bool = False,
    ) -> SupplierModel | None:
        del for_update
        return self._state.suppliers.get(supplier_id)

    async def get_supplier_by_code(self, code: str) -> SupplierModel | None:
        upper = code.upper()
        for supplier in self._state.suppliers.values():
            if supplier.code.upper() == upper:
                return supplier
        return None

    async def add_supplier(self, supplier: SupplierModel) -> SupplierModel:
        self._state.suppliers[supplier.id] = supplier
        return supplier

    async def get_supplier_counts(self, supplier_id: UUID) -> tuple[int, int]:
        mapped = sum(
            1
            for m in self._state.supplier_products.values()
            if m.supplier_id == supplier_id and m.is_active
        )
        open_pos = sum(
            1
            for po in self._state.purchase_orders.values()
            if po.supplier_id == supplier_id
            and po.status
            in {
                PurchaseOrderStatus.DRAFT.value,
                PurchaseOrderStatus.SUBMITTED.value,
                PurchaseOrderStatus.PARTIALLY_RECEIVED.value,
            }
        )
        return mapped, open_pos

    async def list_supplier_products(self, supplier_id: UUID) -> list[SupplierProductJoinedRecord]:
        rows = [m for (sid, _), m in self._state.supplier_products.items() if sid == supplier_id]
        rows.sort(
            key=lambda m: (
                not m.is_active,
                not m.is_preferred,
                self._state.products[m.product_id].name,
            )
        )
        return [
            SupplierProductJoinedRecord(
                mapping=m,
                product=self._state.products[m.product_id],
                inventory=self._state.inventory.get(m.product_id),
            )
            for m in rows
        ]

    async def get_supplier_product(
        self,
        supplier_id: UUID,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> SupplierProductModel | None:
        del for_update
        return self._state.supplier_products.get((supplier_id, product_id))

    async def list_supplier_products_by_ids(
        self,
        supplier_id: UUID,
        product_ids: list[UUID],
    ) -> dict[UUID, SupplierProductModel]:
        result: dict[UUID, SupplierProductModel] = {}
        for pid in product_ids:
            mapping = self._state.supplier_products.get((supplier_id, pid))
            if mapping is not None:
                result[pid] = mapping
        return result

    async def add_supplier_product(self, mapping: SupplierProductModel) -> SupplierProductModel:
        self._state.supplier_products[(mapping.supplier_id, mapping.product_id)] = mapping
        return mapping

    async def delete_supplier_product(self, supplier_id: UUID, product_id: UUID) -> bool:
        return self._state.supplier_products.pop((supplier_id, product_id), None) is not None

    async def list_products_by_ids(self, product_ids: list[UUID]) -> dict[UUID, ProductModel]:
        return {
            pid: self._state.products[pid] for pid in product_ids if pid in self._state.products
        }

    async def list_low_stock_supplier_candidates(
        self,
        supplier_id: UUID,
        *,
        product_ids: list[UUID] | None,
    ) -> list[SupplierProductJoinedRecord]:
        matches: list[SupplierProductJoinedRecord] = []
        for (sid, pid), mapping in self._state.supplier_products.items():
            if sid != supplier_id or not mapping.is_active:
                continue
            product = self._state.products.get(pid)
            inv = self._state.inventory.get(pid)
            if product is None or not product.is_active or inv is None:
                continue
            available = max(Decimal("0.000"), inv.on_hand_qty - inv.reserved_qty)
            if product_ids is not None:
                if pid not in product_ids:
                    continue
            elif available > inv.low_stock_threshold:
                continue
            matches.append(SupplierProductJoinedRecord(mapping, product, inv))
        matches.sort(
            key=lambda r: (
                max(Decimal("0"), r.inventory.on_hand_qty - r.inventory.reserved_qty)
                if r.inventory
                else Decimal("0"),
                r.product.sku,
            )
        )
        return matches

    async def list_purchase_orders(
        self,
        *,
        status_filter: PurchaseOrderStatus | None,
        supplier_id: UUID | None,
        q: str | None,
        limit: int,
        offset: int,
    ) -> tuple[list[PurchaseOrderSummaryRecord], int]:
        rows = list(self._state.purchase_orders.values())
        if status_filter is not None:
            rows = [po for po in rows if po.status == status_filter.value]
        if supplier_id is not None:
            rows = [po for po in rows if po.supplier_id == supplier_id]
        if q:
            needle = q.strip().lower()
            rows = [
                po
                for po in rows
                if needle in po.po_number.lower()
                or needle in self._state.suppliers[po.supplier_id].code.lower()
                or needle in self._state.suppliers[po.supplier_id].name.lower()
            ]
        rows.sort(key=lambda po: (po.created_at, po.po_number), reverse=True)
        total = len(rows)
        page = rows[offset : offset + limit]
        summaries: list[PurchaseOrderSummaryRecord] = []
        for po in page:
            sup = self._state.suppliers[po.supplier_id]
            lines = [i for i in self._state.po_items.values() if i.purchase_order_id == po.id]
            summaries.append(
                PurchaseOrderSummaryRecord(
                    po=po,
                    supplier_code=sup.code,
                    supplier_name=sup.name,
                    line_count=len(lines),
                    total_ordered_qty=sum((i.ordered_qty for i in lines), Decimal("0.000")),
                    total_accepted_qty=sum((i.accepted_qty for i in lines), Decimal("0.000")),
                    total_damaged_qty=sum((i.damaged_qty for i in lines), Decimal("0.000")),
                    total_rejected_qty=sum((i.rejected_qty for i in lines), Decimal("0.000")),
                    total_short_closed_qty=sum(
                        (i.short_closed_qty for i in lines), Decimal("0.000")
                    ),
                    total_outstanding_qty=sum((i.outstanding_qty for i in lines), Decimal("0.000")),
                    total_ordered_cost_excl_vat=sum(
                        (i.ordered_qty * i.unit_cost_excl_vat_snapshot for i in lines),
                        Decimal("0.00"),
                    ),
                    total_accepted_cost_excl_vat=sum(
                        (i.accepted_qty * i.unit_cost_excl_vat_snapshot for i in lines),
                        Decimal("0.00"),
                    ),
                )
            )
        return summaries, total

    async def get_purchase_order(
        self,
        po_id: UUID,
        *,
        for_update: bool = False,
    ) -> PurchaseOrderModel | None:
        del for_update
        return self._state.purchase_orders.get(po_id)

    async def add_purchase_order(self, po: PurchaseOrderModel) -> PurchaseOrderModel:
        self._state.purchase_orders[po.id] = po
        return po

    async def list_purchase_order_items(
        self,
        po_id: UUID,
        *,
        for_update: bool = False,
    ) -> list[PurchaseOrderItemModel]:
        del for_update
        lines = [i for i in self._state.po_items.values() if i.purchase_order_id == po_id]
        lines.sort(key=lambda i: i.product_id)
        return lines

    async def add_purchase_order_item(
        self,
        item: PurchaseOrderItemModel,
    ) -> PurchaseOrderItemModel:
        self._state.po_items[item.id] = item
        return item

    async def delete_purchase_order_items(self, po_id: UUID) -> None:
        to_delete = [
            iid for iid, item in self._state.po_items.items() if item.purchase_order_id == po_id
        ]
        for iid in to_delete:
            del self._state.po_items[iid]

    async def get_receipt_by_idempotency(
        self,
        po_id: UUID,
        idempotency_key: str,
    ) -> GoodsReceiptModel | None:
        for receipt in self._state.receipts.values():
            if receipt.purchase_order_id == po_id and receipt.idempotency_key == idempotency_key:
                return receipt
        return None

    async def add_goods_receipt(self, receipt: GoodsReceiptModel) -> GoodsReceiptModel:
        self._state.receipts[receipt.id] = receipt
        return receipt

    async def add_goods_receipt_item(
        self,
        item: GoodsReceiptItemModel,
    ) -> GoodsReceiptItemModel:
        self._state.receipt_items.append(item)
        return item

    async def list_receipts_for_po(
        self,
        po_id: UUID,
    ) -> list[tuple[GoodsReceiptModel, str | None]]:
        rows = [r for r in self._state.receipts.values() if r.purchase_order_id == po_id]
        rows.sort(key=lambda r: (r.received_at, str(r.id)), reverse=True)
        return [(r, self._state.users.get(r.received_by_user_id)) for r in rows]

    async def list_receipt_items_for_po(
        self,
        receipt_ids: list[UUID],
    ) -> list[GoodsReceiptItemModel]:
        id_set = set(receipt_ids)
        return [item for item in self._state.receipt_items if item.goods_receipt_id in id_set]

    async def get_user_emails(self, user_ids: list[UUID]) -> dict[UUID, str]:
        return {uid: self._state.users[uid] for uid in user_ids if uid in self._state.users}


class _MemoryInventoryRepo:
    def __init__(self, state: _MemoryPurchasingState) -> None:
        self._state = state

    async def lock_inventory_items_ordered(
        self,
        product_ids: list[UUID],
    ) -> dict[UUID, InventoryItemModel]:
        return {
            pid: self._state.inventory[pid]
            for pid in sorted(set(product_ids))
            if pid in self._state.inventory
        }

    async def add_movement(self, movement: InventoryMovementModel) -> InventoryMovementModel:
        self._state.movements.append(movement)
        return movement


class _MemoryAuditRepo:
    def __init__(self, state: _MemoryPurchasingState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


def _seed_state() -> tuple[_MemoryPurchasingState, UUID, UUID, UUID]:
    state = _MemoryPurchasingState()
    mgr_id = uuid4()
    state.users[mgr_id] = "manager@grocerystore.ie"

    cat_id = uuid4()
    tax_id = uuid4()
    p_milk = uuid4()
    p_oats = uuid4()

    state.products[p_milk] = ProductModel(
        id=p_milk,
        category_id=cat_id,
        tax_category_id=tax_id,
        sku="MILK-1L",
        name="Organic Milk 1L",
        slug="organic-milk-1l",
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="1L",
        unit_price_incl_vat=Decimal("2.45"),
        is_active=True,
    )
    state.products[p_oats] = ProductModel(
        id=p_oats,
        category_id=cat_id,
        tax_category_id=tax_id,
        sku="OATS-KG",
        name="Irish Oats Bulk",
        slug="irish-oats-bulk",
        pricing_unit=PricingUnit.KG.value,
        unit_display_label="1 kg",
        unit_price_incl_vat=Decimal("1.95"),
        is_active=True,
    )
    state.inventory[p_milk] = InventoryItemModel(
        product_id=p_milk,
        on_hand_qty=Decimal("3.000"),
        reserved_qty=Decimal("1.000"),
        low_stock_threshold=Decimal("10.000"),
        version=1,
        updated_at=state.now,
    )
    state.inventory[p_oats] = InventoryItemModel(
        product_id=p_oats,
        on_hand_qty=Decimal("20.000"),
        reserved_qty=Decimal("0.000"),
        low_stock_threshold=Decimal("5.000"),
        version=1,
        updated_at=state.now,
    )
    return state, mgr_id, p_milk, p_oats


def _build_service(state: _MemoryPurchasingState) -> PurchasingService:
    return PurchasingService(
        uow_factory=lambda: _FakeUoW(state),  # type: ignore[arg-type, return-value]
        repo_factory=lambda s: _MemoryPurchasingRepo(s),
        inventory_repo_factory=lambda s: _MemoryInventoryRepo(s),  # type: ignore[arg-type, return-value]
        audit_repo_factory=lambda s: _MemoryAuditRepo(s),
        clock=lambda: state.now,
    )


@pytest.mark.unit
async def test_supplier_cost_snapshot_low_stock_draft_and_edit() -> None:
    state, mgr_id, p_milk, p_oats = _seed_state()
    service = _build_service(state)

    supplier = await service.create_supplier(
        SupplierCreateRequest(
            code="sup-dairy",
            name="Emerald Valley Dairy",
            contact_name="Aoife Brennan",
            lead_time_days=1,
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    assert supplier.code == "SUP-DAIRY"

    with pytest.raises(ConflictError) as dup_exc:
        await service.create_supplier(
            SupplierCreateRequest(code="SUP-DAIRY", name="Duplicate"),
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
        )
    assert dup_exc.value.code == "DUPLICATE_SUPPLIER_CODE"

    await service.upsert_supplier_product(
        supplier.id,
        SupplierProductUpsertRequest(
            product_id=p_milk,
            supplier_sku="EVD-101",
            unit_cost_excl_vat=Decimal("1.40"),
            min_order_qty=Decimal("5"),
            is_preferred=True,
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )

    # Low stock PO stays DRAFT and computes shortfall = 10 - (3 - 1) = 8
    draft_po = await service.draft_purchase_order_from_low_stock(
        DraftPurchaseOrderFromLowStockRequest(supplier_id=supplier.id),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    assert draft_po.status == PurchaseOrderStatus.DRAFT
    assert draft_po.submitted_at is None
    assert len(draft_po.items) == 1
    assert draft_po.items[0].ordered_qty == Decimal("8.000")
    assert draft_po.items[0].unit_cost_excl_vat_snapshot == Decimal("1.40")
    assert draft_po.items[0].outstanding_qty == Decimal("8.000")

    # Manager adjusts draft and submits
    await service.upsert_supplier_product(
        supplier.id,
        SupplierProductUpsertRequest(
            product_id=p_oats,
            supplier_sku="EVD-OAT",
            unit_cost_excl_vat=Decimal("0.95"),
            min_order_qty=Decimal("2.500"),
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    edited_po = await service.update_draft_purchase_order(
        draft_po.id,
        PurchaseOrderUpdateRequest(
            items=[
                PurchaseOrderLineInput(product_id=p_milk, ordered_qty=Decimal("100")),
                PurchaseOrderLineInput(product_id=p_oats, ordered_qty=Decimal("12.500")),
            ]
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    assert edited_po.total_ordered_cost_excl_vat == Decimal("151.88")

    # Update supplier unit cost AFTER PO creation -> PO cost snapshot stays 1.40
    await service.upsert_supplier_product(
        supplier.id,
        SupplierProductUpsertRequest(
            product_id=p_milk,
            supplier_sku="EVD-101",
            unit_cost_excl_vat=Decimal("2.10"),
            min_order_qty=Decimal("5"),
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    submitted_po = await service.submit_purchase_order(
        draft_po.id,
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    assert submitted_po.status == PurchaseOrderStatus.SUBMITTED
    milk_line = next(i for i in submitted_po.items if i.product_id == p_milk)
    assert milk_line.unit_cost_excl_vat_snapshot == Decimal("1.40")

    # Cannot edit submitted PO
    with pytest.raises(ConflictError) as edit_exc:
        await service.update_draft_purchase_order(
            submitted_po.id,
            PurchaseOrderUpdateRequest(notes="Late change"),
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
        )
    assert edit_exc.value.code == "INVALID_PO_STATUS"

    # Suppress unused warning check while exercising supplier update
    updated_sup = await service.update_supplier(
        supplier.id,
        SupplierUpdateRequest(lead_time_days=3),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    assert updated_sup.lead_time_days == 3


@pytest.mark.unit
async def test_partial_receiving_idempotency_damaged_rejected_and_close_short() -> None:
    state, mgr_id, p_milk, p_oats = _seed_state()
    service = _build_service(state)

    supplier = await service.create_supplier(
        SupplierCreateRequest(code="SUP-MIX", name="Mixed Farm Foods"),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    for pid, cost in [(p_milk, Decimal("1.50")), (p_oats, Decimal("1.10"))]:
        await service.upsert_supplier_product(
            supplier.id,
            SupplierProductUpsertRequest(product_id=pid, unit_cost_excl_vat=cost),
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
        )

    po = await service.create_purchase_order(
        PurchaseOrderCreateRequest(
            supplier_id=supplier.id,
            items=[
                PurchaseOrderLineInput(product_id=p_milk, ordered_qty=Decimal("100")),
                PurchaseOrderLineInput(product_id=p_oats, ordered_qty=Decimal("10.000")),
            ],
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    po = await service.submit_purchase_order(
        po.id,
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    milk_line = next(i for i in po.items if i.product_id == p_milk)
    oats_line = next(i for i in po.items if i.product_id == p_oats)

    # Missing idempotency key rejected
    with pytest.raises(ValidationDomainError) as key_exc:
        await service.receive_purchase_order(
            po.id,
            GoodsReceiptCreateRequest(
                items=[
                    GoodsReceiptLineInput(
                        purchase_order_item_id=milk_line.id,
                        accepted_qty=Decimal("70"),
                    )
                ]
            ),
            idempotency_key=None,
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
        )
    assert key_exc.value.code == "MISSING_IDEMPOTENCY_KEY"

    # Partial receipt: 70 accepted, 5 damaged, 3 rejected on Milk; full 10.000 accepted on Oats
    receipt_payload = GoodsReceiptCreateRequest(
        notes="Morning pallet delivery",
        items=[
            GoodsReceiptLineInput(
                purchase_order_item_id=milk_line.id,
                accepted_qty=Decimal("70"),
                damaged_qty=Decimal("5"),
                rejected_qty=Decimal("3"),
                note="Crushed top layer",
            ),
            GoodsReceiptLineInput(
                purchase_order_item_id=oats_line.id,
                accepted_qty=Decimal("10.000"),
            ),
        ],
    )
    first = await service.receive_purchase_order(
        po.id,
        receipt_payload,
        idempotency_key="grn-1-key",
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    assert first.replayed is False
    assert first.purchase_order.status == PurchaseOrderStatus.PARTIALLY_RECEIVED
    assert state.inventory[p_milk].on_hand_qty == Decimal("73.000")  # 3 + 70 accepted only
    assert state.inventory[p_oats].on_hand_qty == Decimal("30.000")  # 20 + 10
    assert len(state.movements) == 2
    for mv in state.movements:
        assert mv.reason == InventoryMovementReason.RESTOCK.value
        assert mv.reference_id == first.receipt.id
        assert po.po_number in (mv.note or "")

    milk_after_1 = next(i for i in first.purchase_order.items if i.product_id == p_milk)
    assert milk_after_1.accepted_qty == Decimal("70.000")
    assert milk_after_1.damaged_qty == Decimal("5.000")
    assert milk_after_1.rejected_qty == Decimal("3.000")
    assert milk_after_1.outstanding_qty == Decimal("30.000")

    # Repeated request with same Idempotency-Key MUST NOT double-count inventory
    replay = await service.receive_purchase_order(
        po.id,
        receipt_payload,
        idempotency_key="grn-1-key",
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    assert replay.replayed is True
    assert state.inventory[p_milk].on_hand_qty == Decimal("73.000")
    assert len(state.movements) == 2

    # Same key with different payload -> 409 conflict
    with pytest.raises(ConflictError) as idem_conflict:
        await service.receive_purchase_order(
            po.id,
            GoodsReceiptCreateRequest(
                items=[
                    GoodsReceiptLineInput(
                        purchase_order_item_id=milk_line.id,
                        accepted_qty=Decimal("10"),
                    )
                ]
            ),
            idempotency_key="grn-1-key",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
        )
    assert idem_conflict.value.code == "IDEMPOTENCY_CONFLICT"

    # Over-receiving rejected
    with pytest.raises(ConflictError) as over_exc:
        await service.receive_purchase_order(
            po.id,
            GoodsReceiptCreateRequest(
                items=[
                    GoodsReceiptLineInput(
                        purchase_order_item_id=milk_line.id,
                        accepted_qty=Decimal("31"),
                    )
                ]
            ),
            idempotency_key="grn-over-key",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
        )
    assert over_exc.value.code == "EXCEEDS_OUTSTANDING_QTY"

    # Partially received PO cannot be cancelled
    with pytest.raises(ConflictError) as cancel_exc:
        await service.cancel_purchase_order(
            po.id,
            PurchaseOrderCancelRequest(reason="Try cancel after partial delivery"),
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
        )
    assert cancel_exc.value.code == "INVALID_PO_STATUS"

    # Explicit CLOSE_SHORT closes remaining 30 units with ZERO stock change and records actor/reason
    closed = await service.close_short_purchase_order(
        po.id,
        PurchaseOrderCloseShortRequest(
            reason="Supplier confirmed balance unavailable until next week"
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
    )
    assert closed.status == PurchaseOrderStatus.RECEIVED
    assert closed.closed_short_by_user_id == mgr_id
    assert closed.closed_short_by_email == "manager@grocerystore.ie"
    assert closed.closed_short_reason == "Supplier confirmed balance unavailable until next week"
    milk_final = next(i for i in closed.items if i.product_id == p_milk)
    assert milk_final.ordered_qty == Decimal("100.000")
    assert milk_final.accepted_qty == Decimal("70.000")
    assert milk_final.short_closed_qty == Decimal("30.000")
    assert milk_final.outstanding_qty == Decimal("0.000")
    assert state.inventory[p_milk].on_hand_qty == Decimal("73.000")
    assert len(state.movements) == 2

    # Additional receipt after RECEIVED rejected
    with pytest.raises(ConflictError) as closed_exc:
        await service.receive_purchase_order(
            po.id,
            GoodsReceiptCreateRequest(
                items=[
                    GoodsReceiptLineInput(
                        purchase_order_item_id=milk_line.id,
                        damaged_qty=Decimal("1"),
                    )
                ]
            ),
            idempotency_key="grn-late-key",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
        )
    assert closed_exc.value.code == "INVALID_PO_STATUS"


@pytest.mark.unit
async def test_draft_po_can_draft_with_explicit_product_selection_and_cancel() -> None:
    state, mgr_id, _p_milk, p_oats = _seed_state()
    service = _build_service(state)

    supplier = await service.create_supplier(
        SupplierCreateRequest(code="SUP-CAT", name="Catalogue Supplier"),
        actor_user_id=mgr_id,
        actor_role=UserRole.ADMIN,
    )
    await service.upsert_supplier_product(
        supplier.id,
        SupplierProductUpsertRequest(product_id=p_oats, unit_cost_excl_vat=Decimal("1.05")),
        actor_user_id=mgr_id,
        actor_role=UserRole.ADMIN,
    )

    # Without low-stock match on oats (20 >= threshold 5), automatic low-stock fails cleanly
    with pytest.raises(ValidationDomainError) as none_exc:
        await service.draft_purchase_order_from_low_stock(
            DraftPurchaseOrderFromLowStockRequest(supplier_id=supplier.id),
            actor_user_id=mgr_id,
            actor_role=UserRole.ADMIN,
        )
    assert none_exc.value.code == "NO_LOW_STOCK_ITEMS_FOR_SUPPLIER"

    # Explicit item selection succeeds and stays DRAFT until cancelled
    po = await service.draft_purchase_order_from_low_stock(
        DraftPurchaseOrderFromLowStockRequest(
            supplier_id=supplier.id,
            items=[
                DraftPurchaseOrderFromLowStockItemInput(
                    product_id=p_oats,
                    ordered_qty=Decimal("4.500"),
                )
            ],
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.ADMIN,
    )
    assert po.status == PurchaseOrderStatus.DRAFT
    assert po.items[0].ordered_qty == Decimal("4.500")

    cancelled = await service.cancel_purchase_order(
        po.id,
        PurchaseOrderCancelRequest(reason="Switched supplier"),
        actor_user_id=mgr_id,
        actor_role=UserRole.ADMIN,
    )
    assert cancelled.status == PurchaseOrderStatus.CANCELLED
    assert cancelled.cancellation_reason == "Switched supplier"
