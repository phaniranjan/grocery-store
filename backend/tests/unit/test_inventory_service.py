from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.core.security import UserRole
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.inventory import service as inventory_service_module
from app.modules.inventory.models import (
    InventoryItemModel,
    InventoryMovementModel,
    InventoryMovementReason,
)
from app.modules.inventory.schemas import InventoryAdjustmentRequest
from app.modules.inventory.service import InventoryService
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
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.movements: list[InventoryMovementModel] = []
        self.audit_logs: list[AuditLogModel] = []
        self.locked_order_calls: list[list[UUID]] = []
        self.now = now


class _MemoryInventoryRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def list_inventory_items(
        self,
        *,
        q: str | None,
        low_stock_only: bool,
        out_of_stock_only: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[InventoryItemModel, ProductModel]], int]:
        rows: list[tuple[InventoryItemModel, ProductModel]] = []
        needle = q.strip().lower() if q else ""
        for product_id, inv in self._state.inventory.items():
            product = self._state.products[product_id]
            available = max(Decimal("0.000"), inv.on_hand_qty - inv.reserved_qty)
            if needle and (
                needle not in product.sku.lower()
                and needle not in product.name.lower()
                and needle not in (product.barcode or "").lower()
            ):
                continue
            if low_stock_only and available > inv.low_stock_threshold:
                continue
            if out_of_stock_only and available > Decimal("0.000"):
                continue
            rows.append((inv, product))
        rows.sort(key=lambda pair: (pair[1].name, pair[1].sku))
        total = len(rows)
        return rows[offset : offset + limit], total

    async def get_inventory_with_product(
        self,
        product_id: UUID,
        *,
        for_update: bool = False,
    ) -> tuple[InventoryItemModel, ProductModel] | None:
        _ = for_update
        inv = self._state.inventory.get(product_id)
        product = self._state.products.get(product_id)
        if inv is None or product is None:
            return None
        return inv, product

    async def get_products_by_skus(self, skus: list[str]) -> dict[str, ProductModel]:
        wanted = set(skus)
        return {
            product.sku: product
            for product in self._state.products.values()
            if product.sku in wanted
        }

    async def lock_inventory_items_ordered(
        self,
        product_ids: list[UUID],
    ) -> dict[UUID, InventoryItemModel]:
        ordered = sorted(set(product_ids))
        self._state.locked_order_calls.append(ordered)
        return {pid: self._state.inventory[pid] for pid in ordered if pid in self._state.inventory}

    async def add_movement(self, movement: InventoryMovementModel) -> InventoryMovementModel:
        self._state.movements.append(movement)
        return movement

    async def list_movements(
        self,
        product_id: UUID,
        *,
        reason: InventoryMovementReason | None,
        limit: int,
        offset: int,
    ) -> tuple[list[InventoryMovementModel], int]:
        rows = [
            m
            for m in self._state.movements
            if m.product_id == product_id and (reason is None or m.reason == reason.value)
        ]
        rows.sort(key=lambda m: (m.created_at, str(m.id)), reverse=True)
        return rows[offset : offset + limit], len(rows)


class _MemoryAuditRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


def _seed_product(
    state: _MemoryState,
    *,
    sku: str,
    name: str,
    pricing_unit: PricingUnit = PricingUnit.UNIT,
    on_hand: Decimal = Decimal("10.000"),
    reserved: Decimal = Decimal("2.000"),
    threshold: Decimal = Decimal("5.000"),
) -> ProductModel:
    product = ProductModel(
        id=uuid4(),
        category_id=uuid4(),
        tax_category_id=uuid4(),
        sku=sku,
        barcode="539000100001",
        name=name,
        slug=sku.lower(),
        brand="Glen",
        description=None,
        pricing_unit=pricing_unit.value,
        unit_display_label="1 pack" if pricing_unit == PricingUnit.UNIT else "1 kg",
        estimated_weight_grams=1000 if pricing_unit == PricingUnit.KG else None,
        unit_price_incl_vat=Decimal("3.50"),
        compare_at_price=None,
        deposit_amount_eur=Decimal("0.00"),
        allergens=[],
        dietary_tags=[],
        image_url=None,
        is_age_restricted=False,
        is_active=True,
        created_at=state.now,
        updated_at=state.now,
    )
    inv = InventoryItemModel(
        product_id=product.id,
        on_hand_qty=on_hand,
        reserved_qty=reserved,
        low_stock_threshold=threshold,
        version=1,
        updated_at=state.now,
    )
    state.products[product.id] = product
    state.inventory[product.id] = inv
    return product


def _build_service(state: _MemoryState) -> InventoryService:
    def _tick() -> datetime:
        state.now = state.now + timedelta(seconds=1)
        return state.now

    return InventoryService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        inventory_repo_factory=lambda _s: _MemoryInventoryRepo(state),
        audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
        clock=_tick,
    )


@pytest.mark.unit
def test_inventory_adjustment_schema_validation_rejects_floats_and_invalid_combinations() -> None:
    with pytest.raises(ValidationError):
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.RESTOCK,
            delta_qty=5.0,  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.STOCK_TAKE,
            delta_qty=Decimal("1"),
            counted_qty=Decimal("11"),
        )

    with pytest.raises(ValidationError):
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.RESTOCK,
            counted_qty=Decimal("10"),
        )

    with pytest.raises(ValidationError):
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.ORDER_COMMIT, delta_qty=Decimal("1")
        )

    with pytest.raises(ValidationError):
        InventoryAdjustmentRequest()

    with pytest.raises(ValidationError):
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.RESTOCK, delta_qty=Decimal("1.0005")
        )

    with pytest.raises(ValidationError):
        InventoryAdjustmentRequest(reason=InventoryMovementReason.RESTOCK, delta_qty=Decimal("-2"))

    with pytest.raises(ValidationError):
        InventoryAdjustmentRequest(reason=InventoryMovementReason.DAMAGE, delta_qty=Decimal("2"))


@pytest.mark.unit
async def test_inventory_listing_adjustments_thresholds_and_movement_history() -> None:
    now = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
    state = _MemoryState(now=now)
    apples = _seed_product(
        state,
        sku="APPLES-KG",
        name="Irish Apples",
        pricing_unit=PricingUnit.KG,
        on_hand=Decimal("6.000"),
        reserved=Decimal("2.000"),
        threshold=Decimal("5.000"),
    )
    milk = _seed_product(
        state,
        sku="MILK-1L",
        name="Whole Milk 1L",
        pricing_unit=PricingUnit.UNIT,
        on_hand=Decimal("20.000"),
        reserved=Decimal("0.000"),
        threshold=Decimal("5.000"),
    )
    service = _build_service(state)
    mgr_id = uuid4()

    # low_stock_only matches apples (available 4.000 <= 5.000), excludes milk (20.000 > 5.000)
    low_stock = await service.list_inventory(low_stock_only=True)
    assert low_stock.total == 1
    assert low_stock.items[0].product_id == apples.id
    assert low_stock.items[0].available_qty == Decimal("4.000")
    assert low_stock.items[0].low_stock is True
    assert low_stock.items[0].in_stock is True

    # Fractional qty forbidden on UNIT-priced milk
    with pytest.raises(ValidationDomainError, match="whole-number"):
        await service.adjust_inventory(
            milk.id,
            InventoryAdjustmentRequest(
                reason=InventoryMovementReason.RESTOCK,
                delta_qty=Decimal("2.500"),
            ),
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address="127.0.0.1",
            request_id="req-1",
        )

    # Excessive scale (>3 decimals) forbidden in service layer without silent rounding
    with pytest.raises(ValidationDomainError, match="Numeric\\(10, 3\\)"):
        await service.adjust_inventory(
            apples.id,
            InventoryAdjustmentRequest.model_construct(
                reason=InventoryMovementReason.RESTOCK,
                delta_qty=Decimal("1.0005"),
                counted_qty=None,
                low_stock_threshold=None,
                note=None,
            ),
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="req-2",
        )

    # Cannot reduce on_hand_qty below reserved_qty (reserved = 2.000 on apples)
    with pytest.raises(ConflictError, match="reserved"):
        await service.adjust_inventory(
            apples.id,
            InventoryAdjustmentRequest(
                reason=InventoryMovementReason.DAMAGE,
                delta_qty=Decimal("-4.500"),
            ),
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="req-5",
        )

    # Valid KG fractional restock + threshold update
    restock = await service.adjust_inventory(
        apples.id,
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.RESTOCK,
            delta_qty=Decimal("4.250"),
            low_stock_threshold=Decimal("3.000"),
            note="Morning farm delivery",
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address="127.0.0.1",
        request_id="req-6",
    )
    assert restock.item.on_hand_qty == Decimal("10.250")
    assert restock.item.available_qty == Decimal("8.250")
    assert restock.item.low_stock is False
    assert restock.item.version == 2
    assert restock.movement is not None
    assert restock.movement.delta_qty == Decimal("4.250")

    # STOCK_TAKE using counted_qty
    stock_take = await service.adjust_inventory(
        apples.id,
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.STOCK_TAKE,
            counted_qty=Decimal("9.500"),
            note="Evening recount",
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id="req-7",
    )
    assert stock_take.item.on_hand_qty == Decimal("9.500")
    assert stock_take.movement is not None
    assert stock_take.movement.delta_qty == Decimal("-0.750")

    # Movement history returned reverse chronologically
    movements = await service.list_movements(apples.id, limit=10, offset=0)
    assert movements.total == 2
    assert [m.reason for m in movements.items] == [
        InventoryMovementReason.STOCK_TAKE,
        InventoryMovementReason.RESTOCK,
    ]

    with pytest.raises(NotFoundError):
        await service.list_movements(uuid4(), limit=10, offset=0)


@pytest.mark.unit
async def test_bulk_csv_import_validates_atomically_and_locks_in_product_id_order() -> None:
    now = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
    state = _MemoryState(now=now)
    p1 = _seed_product(
        state,
        sku="Z-SKU",
        name="Zed Milk",
        pricing_unit=PricingUnit.UNIT,
        on_hand=Decimal("5.000"),
        reserved=Decimal("1.000"),
    )
    p2 = _seed_product(
        state,
        sku="A-SKU",
        name="Alpha Bread",
        pricing_unit=PricingUnit.UNIT,
        on_hand=Decimal("8.000"),
        reserved=Decimal("3.000"),
    )
    service = _build_service(state)
    mgr_id = uuid4()

    # Missing required header rejected
    with pytest.raises(ValidationDomainError, match="counted_qty"):
        await service.bulk_import_csv(
            b"sku,qty\nA-SKU,10\n",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="csv-1",
        )

    # Duplicate SKU in CSV rejected atomically
    with pytest.raises(ValidationDomainError, match="Duplicate"):
        await service.bulk_import_csv(
            b"sku,counted_qty\nA-SKU,10\nA-SKU,12\n",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="csv-2",
        )

    # If row 2 falls below reserved_qty (3.000), row 1 must NOT be mutated
    with pytest.raises(ConflictError, match="reserved"):
        await service.bulk_import_csv(
            b"sku,counted_qty\nZ-SKU,9\nA-SKU,2\n",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="csv-3",
        )
    assert state.inventory[p1.id].on_hand_qty == Decimal("5.000")
    assert state.inventory[p2.id].on_hand_qty == Decimal("8.000")

    # Valid UTF-8-BOM CSV updates both rows, acquires locks in sorted product_id ASC order
    csv_payload = (
        "\ufeffsku,counted_qty,low_stock_threshold,note\n"
        "Z-SKU,12,4,Evening count\n"
        "A-SKU,8,,Verified unchanged\n"
    ).encode("utf-8")
    result = await service.bulk_import_csv(
        csv_payload,
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address="127.0.0.1",
        request_id="csv-4",
    )
    assert result.processed_count == 2
    assert result.adjusted_count == 1
    assert result.skipped_count == 1
    assert state.locked_order_calls[-1] == sorted([p1.id, p2.id])
    assert state.inventory[p1.id].on_hand_qty == Decimal("12.000")
    assert state.inventory[p1.id].low_stock_threshold == Decimal("4.000")
    assert state.inventory[p1.id].version == 2
    assert state.inventory[p2.id].on_hand_qty == Decimal("8.000")
    assert state.inventory[p2.id].version == 1
    assert len(state.movements) == 1
    assert state.movements[0].product_id == p1.id
    assert {m.reference_id for m in state.movements} == {result.batch_id}
    assert state.audit_logs[-1].action == "INVENTORY_BULK_IMPORTED"
    assert state.audit_logs[-1].after_state is not None
    assert state.audit_logs[-1].after_state["skipped_count"] == 1


@pytest.mark.unit
async def test_inventory_search_filters_version_conflict_threshold_and_export() -> None:
    now = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
    state = _MemoryState(now=now)
    apples = _seed_product(
        state,
        sku="APPLES-KG",
        name="Irish Apples",
        pricing_unit=PricingUnit.KG,
        on_hand=Decimal("6.000"),
        reserved=Decimal("1.000"),
        threshold=Decimal("5.000"),
    )
    apples.barcode = "539111222333"
    empty_item = _seed_product(
        state,
        sku="EMPTY-TEA",
        name="Barry Tea Gold",
        pricing_unit=PricingUnit.UNIT,
        on_hand=Decimal("2.000"),
        reserved=Decimal("2.000"),
        threshold=Decimal("4.000"),
    )
    empty_item.barcode = "539999888777"
    service = _build_service(state)
    mgr_id = uuid4()

    by_barcode = await service.list_inventory(q="539999888777")
    assert by_barcode.total == 1
    assert by_barcode.items[0].product_id == empty_item.id

    out_of_stock = await service.list_inventory(out_of_stock_only=True)
    assert [item.sku for item in out_of_stock.items] == ["EMPTY-TEA"]
    assert out_of_stock.items[0].in_stock is False

    # Threshold-only update leaves movement=None and audit after_state["reason"] as None
    threshold_res = await service.adjust_inventory(
        apples.id,
        InventoryAdjustmentRequest(low_stock_threshold=Decimal("3.500")),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address="127.0.0.1",
        request_id="thr-1",
    )
    assert threshold_res.movement is None
    assert threshold_res.item.low_stock_threshold == Decimal("3.500")
    assert threshold_res.item.version == 2
    assert state.audit_logs[-1].action == "INVENTORY_THRESHOLD_UPDATED"
    assert state.audit_logs[-1].after_state is not None
    assert state.audit_logs[-1].after_state["reason"] is None

    # Stale expected_version returns ConflictError
    with pytest.raises(ConflictError, match="updated by another user"):
        await service.adjust_inventory(
            apples.id,
            InventoryAdjustmentRequest(
                reason=InventoryMovementReason.EXPIRY,
                delta_qty=Decimal("-1.000"),
                expected_version=1,
            ),
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="ver-conflict",
        )

    # Matching expected_version + EXPIRY + STOCK_TAKE delta work cleanly
    expiry_res = await service.adjust_inventory(
        apples.id,
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.EXPIRY,
            delta_qty=Decimal("-1.000"),
            expected_version=2,
            note="Past best-before",
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id="exp-1",
    )
    assert expiry_res.item.version == 3
    assert expiry_res.item.on_hand_qty == Decimal("5.000")

    await service.adjust_inventory(
        apples.id,
        InventoryAdjustmentRequest(
            reason=InventoryMovementReason.STOCK_TAKE,
            delta_qty=Decimal("0.500"),
            expected_version=3,
        ),
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id="st-delta",
    )

    expiry_only = await service.list_movements(
        apples.id, reason=InventoryMovementReason.EXPIRY, limit=10, offset=0
    )
    assert expiry_only.total == 1
    assert expiry_only.items[0].note == "Past best-before"

    paged = await service.list_movements(apples.id, reason=None, limit=1, offset=1)
    assert paged.total == 2
    assert len(paged.items) == 1
    assert paged.items[0].reason == InventoryMovementReason.EXPIRY

    csv_export = await service.export_inventory_csv(q="APPLES")
    assert csv_export.splitlines() == [
        "sku,counted_qty,low_stock_threshold,reason,note",
        "APPLES-KG,5.500,3.500,STOCK_TAKE,",
    ]


@pytest.mark.unit
async def test_export_inventory_csv_rejects_when_matching_total_exceeds_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
    state = _MemoryState(now=now)
    for idx in range(3):
        _seed_product(
            state,
            sku=f"SKU-{idx}",
            name=f"Item {idx}",
            pricing_unit=PricingUnit.UNIT,
            on_hand=Decimal("5.000"),
            reserved=Decimal("0.000"),
        )
    service = _build_service(state)
    monkeypatch.setattr(inventory_service_module, "_MAX_EXPORT_ROWS", 2)

    with pytest.raises(ValidationDomainError, match="Apply a search term or stock filter") as exc:
        await service.export_inventory_csv()

    assert exc.value.code == "INVENTORY_EXPORT_TOO_LARGE"
    assert exc.value.details == [{"total": 3, "max_rows": 2}]

    filtered = await service.export_inventory_csv(q="SKU-0")
    assert len(filtered.splitlines()) == 2


@pytest.mark.unit
async def test_bulk_csv_reason_direction_extra_columns_and_edge_cases() -> None:
    now = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
    state = _MemoryState(now=now)
    milk = _seed_product(
        state,
        sku="MILK-1L",
        name="Milk 1L",
        pricing_unit=PricingUnit.UNIT,
        on_hand=Decimal("20.000"),
        reserved=Decimal("1.000"),
        threshold=Decimal("5.000"),
    )
    cheese = _seed_product(
        state,
        sku="CHEESE-KG",
        name="Cheddar KG",
        pricing_unit=PricingUnit.KG,
        on_hand=Decimal("10.000"),
        reserved=Decimal("0.000"),
        threshold=Decimal("2.000"),
    )
    bread = _seed_product(
        state,
        sku="BREAD-1",
        name="Sourdough",
        pricing_unit=PricingUnit.UNIT,
        on_hand=Decimal("15.000"),
        reserved=Decimal("0.000"),
        threshold=Decimal("3.000"),
    )
    service = _build_service(state)
    mgr_id = uuid4()

    # Empty, bad encoding, extra columns, forbidden reason, UNIT fractional qty
    with pytest.raises(ValidationDomainError, match="empty"):
        await service.bulk_import_csv(
            b"",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="e1",
        )
    with pytest.raises(ValidationDomainError, match="UTF-8"):
        await service.bulk_import_csv(
            b"\xff\xfe\x00",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="e2",
        )
    with pytest.raises(ValidationDomainError, match="extra column"):
        await service.bulk_import_csv(
            b"sku,counted_qty\nMILK-1L,20,extra-col\n",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="e3",
        )
    with pytest.raises(ValidationDomainError, match="forbidden"):
        await service.bulk_import_csv(
            b"sku,counted_qty,reason\nMILK-1L,22,ORDER_COMMIT\n",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="e4",
        )
    with pytest.raises(ValidationDomainError, match="whole-number"):
        await service.bulk_import_csv(
            b"sku,counted_qty\nMILK-1L,20.5\n",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="e5",
        )

    # Contradictory reason directions rejected atomically before any update:
    # MILK-1L = 20 -> 17 (RESTOCK invalid); CHEESE-KG = 10 -> 12 (DAMAGE invalid)
    with pytest.raises(ValidationDomainError, match="RESTOCK requires positive delta") as exc_info:
        await service.bulk_import_csv(
            b"sku,counted_qty,reason\nMILK-1L,17,RESTOCK\nCHEESE-KG,12,DAMAGE\nBREAD-1,18,RESTOCK\n",
            actor_user_id=mgr_id,
            actor_role=UserRole.STORE_MANAGER,
            ip_address=None,
            request_id="e6",
        )
    assert exc_info.value.code == "INVALID_CSV_ADJUSTMENT"
    assert len(exc_info.value.details) == 2
    assert state.inventory[bread.id].on_hand_qty == Decimal("15.000")
    assert state.movements == []

    # Valid mixed CSV:
    # - MILK-1L: 20 -> 25 (RESTOCK, delta +5) -> adjusted + movement
    # - CHEESE-KG: 10 -> 7.500 (DAMAGE, delta -2.500) -> adjusted + movement
    # - BREAD-1: 15 -> 15 (delta 0, threshold unchanged) -> skipped, NO movement, NO version bump
    csv_ok = (
        b"sku,counted_qty,low_stock_threshold,reason,note\n"
        b"MILK-1L,25,,RESTOCK,Supplier crate\n"
        b"CHEESE-KG,7.500,,DAMAGE,Broken seal\n"
        b"BREAD-1,15,,STOCK_TAKE,Count matched\n"
    )
    res = await service.bulk_import_csv(
        csv_ok,
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address="127.0.0.1",
        request_id="ok-1",
    )
    assert res.processed_count == 3
    assert res.adjusted_count == 2
    assert res.skipped_count == 1
    assert state.inventory[milk.id].on_hand_qty == Decimal("25.000")
    assert state.inventory[cheese.id].on_hand_qty == Decimal("7.500")
    assert state.inventory[bread.id].version == 1
    assert len(state.movements) == 2
    assert {m.reason: m.delta_qty for m in state.movements} == {
        InventoryMovementReason.RESTOCK.value: Decimal("5.000"),
        InventoryMovementReason.DAMAGE.value: Decimal("-2.500"),
    }

    # Threshold-only change when stock count matches updates threshold without 0.000 movement
    threshold_csv = b"sku,counted_qty,low_stock_threshold\nBREAD-1,15,6\n"
    thr_only = await service.bulk_import_csv(
        threshold_csv,
        actor_user_id=mgr_id,
        actor_role=UserRole.STORE_MANAGER,
        ip_address=None,
        request_id="ok-2",
    )
    assert thr_only.processed_count == 1
    assert thr_only.adjusted_count == 1
    assert thr_only.skipped_count == 0
    assert state.inventory[bread.id].low_stock_threshold == Decimal("6.000")
    assert state.inventory[bread.id].version == 2
    assert len(state.movements) == 2
