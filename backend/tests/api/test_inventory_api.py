from datetime import UTC, datetime, timedelta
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
from app.modules.catalogue.models import PricingUnit, ProductModel
from app.modules.inventory import service as inventory_service_module
from app.modules.inventory.dependencies import get_inventory_service
from app.modules.inventory.models import (
    InventoryItemModel,
    InventoryMovementModel,
    InventoryMovementReason,
)
from app.modules.inventory.service import InventoryService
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
        self.users: dict[UUID, UserModel] = {}
        self.products: dict[UUID, ProductModel] = {}
        self.inventory: dict[UUID, InventoryItemModel] = {}
        self.movements: list[InventoryMovementModel] = []
        self.audit_logs: list[AuditLogModel] = []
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
        return rows[offset : offset + limit], len(rows)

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
        return {p.sku: p for p in self._state.products.values() if p.sku in wanted}

    async def lock_inventory_items_ordered(
        self, product_ids: list[UUID]
    ) -> dict[UUID, InventoryItemModel]:
        return {
            pid: self._state.inventory[pid]
            for pid in sorted(set(product_ids))
            if pid in self._state.inventory
        }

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

    def _tick() -> datetime:
        state.now = state.now + timedelta(seconds=1)
        return state.now

    service = InventoryService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        inventory_repo_factory=lambda _s: _MemoryInventoryRepo(state),
        audit_repo_factory=lambda _s: _MemoryAuditRepo(state),
        clock=_tick,
    )
    app.dependency_overrides[get_inventory_service] = lambda: service
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(state)
    return app, settings


@pytest.mark.api
async def test_inventory_rbac_matrix_adjust_movements_and_csv_import() -> None:
    now = datetime.now(UTC)
    state = _MemoryState(now=now)
    app, settings = _create_test_app(state)

    tokens: dict[UserRole, str] = {}
    for role in (UserRole.CUSTOMER, UserRole.PICKER_STAFF, UserRole.STORE_MANAGER, UserRole.ADMIN):
        user = UserModel(
            id=uuid4(),
            email=f"{role.value.lower()}@grocerystore.ie",
            password_hash="h",
            role=role.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        state.users[user.id] = user
        tokens[role] = create_access_token(
            subject=str(user.id), role=role, settings=settings, now=now
        )

    product = ProductModel(
        id=uuid4(),
        category_id=uuid4(),
        tax_category_id=uuid4(),
        sku="BUTTER-250",
        barcode="539000200001",
        name="Kerrygold Butter 250g",
        slug="kerrygold-butter-250g",
        brand="Kerrygold",
        description=None,
        pricing_unit=PricingUnit.UNIT.value,
        unit_display_label="250g",
        estimated_weight_grams=None,
        unit_price_incl_vat=Decimal("3.99"),
        compare_at_price=None,
        deposit_amount_eur=Decimal("0.00"),
        allergens=[],
        dietary_tags=[],
        image_url=None,
        is_age_restricted=False,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.products[product.id] = product
    state.inventory[product.id] = InventoryItemModel(
        product_id=product.id,
        on_hand_qty=Decimal("4.000"),
        reserved_qty=Decimal("1.000"),
        low_stock_threshold=Decimal("5.000"),
        version=1,
        updated_at=now,
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Anonymous rejected with 401 across all inventory endpoints
        assert (await client.get("/api/v1/admin/inventory")).status_code == 401
        assert (await client.get("/api/v1/admin/inventory/export")).status_code == 401
        assert (
            await client.post(
                f"/api/v1/admin/inventory/{product.id}/adjust",
                json={"reason": "RESTOCK", "delta_qty": "1"},
            )
        ).status_code == 401
        assert (
            await client.post(
                "/api/v1/admin/inventory/bulk-import",
                files={"file": ("stock.csv", b"sku,counted_qty\nBUTTER-250,10\n", "text/csv")},
            )
        ).status_code == 401
        assert (
            await client.get(f"/api/v1/admin/inventory/{product.id}/movements")
        ).status_code == 401

        # Customer rejected with 403 across all inventory endpoints
        cust_headers = {"Authorization": f"Bearer {tokens[UserRole.CUSTOMER]}"}
        assert (
            await client.get("/api/v1/admin/inventory", headers=cust_headers)
        ).status_code == 403
        assert (
            await client.get("/api/v1/admin/inventory/export", headers=cust_headers)
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/admin/inventory/{product.id}/adjust",
                json={"reason": "RESTOCK", "delta_qty": "5"},
                headers=cust_headers,
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/admin/inventory/bulk-import",
                files={"file": ("stock.csv", b"sku,counted_qty\nBUTTER-250,10\n", "text/csv")},
                headers=cust_headers,
            )
        ).status_code == 403
        assert (
            await client.get(
                f"/api/v1/admin/inventory/{product.id}/movements",
                headers=cust_headers,
            )
        ).status_code == 403

        # Picker staff can read /admin/inventory,
        # but is 403 on export, adjust, bulk-import, and movements
        picker_headers = {"Authorization": f"Bearer {tokens[UserRole.PICKER_STAFF]}"}
        picker_list = await client.get(
            "/api/v1/admin/inventory?low_stock_only=true&q=539000200001",
            headers=picker_headers,
        )
        assert picker_list.status_code == 200
        assert picker_list.json()["total"] == 1
        assert picker_list.json()["items"][0]["low_stock"] is True

        assert (
            await client.get("/api/v1/admin/inventory/export", headers=picker_headers)
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/admin/inventory/{product.id}/adjust",
                json={"reason": "RESTOCK", "delta_qty": "5"},
                headers=picker_headers,
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/v1/admin/inventory/bulk-import",
                files={"file": ("stock.csv", b"sku,counted_qty\nBUTTER-250,10\n", "text/csv")},
                headers=picker_headers,
            )
        ).status_code == 403
        assert (
            await client.get(
                f"/api/v1/admin/inventory/{product.id}/movements",
                headers=picker_headers,
            )
        ).status_code == 403

        # Store Manager can adjust, bulk-import, and read movements
        mgr_headers = {"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"}
        adjust_resp = await client.post(
            f"/api/v1/admin/inventory/{product.id}/adjust",
            json={
                "reason": "RESTOCK",
                "delta_qty": "6",
                "note": "Crate delivery",
            },
            headers=mgr_headers,
        )
        assert adjust_resp.status_code == 200
        assert adjust_resp.json()["item"]["on_hand_qty"] == "10.000"
        assert adjust_resp.json()["item"]["available_qty"] == "9.000"
        assert adjust_resp.json()["item"]["low_stock"] is False

        # Bulk CSV import rejecting below-reserved returns 409 error envelope
        bad_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={"file": ("stock.csv", b"sku,counted_qty\nBUTTER-250,0\n", "text/csv")},
            headers=mgr_headers,
        )
        assert bad_csv.status_code == 409
        assert bad_csv.json()["error"]["code"] == "STOCK_BELOW_RESERVED"

        good_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={
                "file": (
                    "stock.csv",
                    b"sku,counted_qty,low_stock_threshold,note\nBUTTER-250,15,4,Weekly take\n",
                    "text/csv",
                )
            },
            headers=mgr_headers,
        )
        assert good_csv.status_code == 200
        assert good_csv.json()["processed_count"] == 1
        assert good_csv.json()["adjusted_count"] == 1
        assert good_csv.json()["skipped_count"] == 0
        assert good_csv.json()["items"][0]["on_hand_qty"] == "15.000"

        # Extra-column CSV returns clean 422 (no 500) and contradictory RESTOCK returns 422
        extra_col_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={
                "file": (
                    "extra.csv",
                    b"sku,counted_qty\nBUTTER-250,15,unexpected\n",
                    "text/csv",
                )
            },
            headers=mgr_headers,
        )
        assert extra_col_csv.status_code == 422
        assert extra_col_csv.json()["error"]["code"] == "INVALID_CSV_ROW"

        bad_reason_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={
                "file": (
                    "bad-reason.csv",
                    b"sku,counted_qty,reason\nBUTTER-250,12,RESTOCK\n",
                    "text/csv",
                )
            },
            headers=mgr_headers,
        )
        assert bad_reason_csv.status_code == 422
        assert bad_reason_csv.json()["error"]["code"] == "INVALID_CSV_ADJUSTMENT"

        # No-op bulk CSV skips without recording a 0.000 movement
        noop_csv = await client.post(
            "/api/v1/admin/inventory/bulk-import",
            files={"file": ("noop.csv", b"sku,counted_qty\nBUTTER-250,15\n", "text/csv")},
            headers=mgr_headers,
        )
        assert noop_csv.status_code == 200
        assert noop_csv.json()["adjusted_count"] == 0
        assert noop_csv.json()["skipped_count"] == 1

        movements_resp = await client.get(
            f"/api/v1/admin/inventory/{product.id}/movements?reason=STOCK_TAKE",
            headers=mgr_headers,
        )
        assert movements_resp.status_code == 200
        assert movements_resp.json()["total"] == 1
        assert movements_resp.json()["items"][0]["reason"] == "STOCK_TAKE"

        # ADMIN can access export, adjust (with expected_version check), and movements
        admin_headers = {"Authorization": f"Bearer {tokens[UserRole.ADMIN]}"}
        export_resp = await client.get("/api/v1/admin/inventory/export", headers=admin_headers)
        assert export_resp.status_code == 200
        assert "text/csv" in export_resp.headers["content-type"]
        assert "BUTTER-250,15.000,4.000,STOCK_TAKE," in export_resp.text

        stale_adjust = await client.post(
            f"/api/v1/admin/inventory/{product.id}/adjust",
            json={"reason": "DAMAGE", "delta_qty": "-1", "expected_version": 1},
            headers=admin_headers,
        )
        assert stale_adjust.status_code == 409
        assert stale_adjust.json()["error"]["code"] == "INVENTORY_VERSION_CONFLICT"

        admin_adjust = await client.post(
            f"/api/v1/admin/inventory/{product.id}/adjust",
            json={"reason": "DAMAGE", "delta_qty": "-1", "expected_version": 3},
            headers=admin_headers,
        )
        assert admin_adjust.status_code == 200
        assert admin_adjust.json()["item"]["on_hand_qty"] == "14.000"


@pytest.mark.api
async def test_inventory_export_rejects_oversized_result_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    state = _MemoryState(now=now)
    app, settings = _create_test_app(state)
    mgr = UserModel(
        id=uuid4(),
        email="mgr-export@grocerystore.ie",
        password_hash="h",
        role=UserRole.STORE_MANAGER.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    state.users[mgr.id] = mgr
    token = create_access_token(
        subject=str(mgr.id), role=UserRole.STORE_MANAGER, settings=settings, now=now
    )
    for idx in range(3):
        prod = ProductModel(
            id=uuid4(),
            category_id=uuid4(),
            tax_category_id=uuid4(),
            sku=f"EXP-{idx}",
            barcode=None,
            name=f"Export Item {idx}",
            slug=f"export-item-{idx}",
            brand="Glen",
            description=None,
            pricing_unit=PricingUnit.UNIT.value,
            unit_display_label="1 pack",
            estimated_weight_grams=None,
            unit_price_incl_vat=Decimal("1.99"),
            compare_at_price=None,
            deposit_amount_eur=Decimal("0.00"),
            allergens=[],
            dietary_tags=[],
            image_url=None,
            is_age_restricted=False,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        state.products[prod.id] = prod
        state.inventory[prod.id] = InventoryItemModel(
            product_id=prod.id,
            on_hand_qty=Decimal("5.000"),
            reserved_qty=Decimal("0.000"),
            low_stock_threshold=Decimal("2.000"),
            version=1,
            updated_at=now,
        )

    monkeypatch.setattr(inventory_service_module, "_MAX_EXPORT_ROWS", 2)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/admin/inventory/export",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "INVENTORY_EXPORT_TOO_LARGE"
        assert resp.json()["error"]["details"] == [{"total": 3, "max_rows": 2}]

        filtered = await client.get(
            "/api/v1/admin/inventory/export?q=EXP-1",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert filtered.status_code == 200
        assert "EXP-1,5.000,2.000,STOCK_TAKE," in filtered.text
