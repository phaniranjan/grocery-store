from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.admin_reporting import service as reporting_service_module
from app.modules.admin_reporting.dependencies import get_admin_reporting_service
from app.modules.admin_reporting.repository import (
    DailyOrderAggregateRecord,
    DailyRefundAggregateRecord,
    LowStockRowRecord,
    VatMerchandiseAggregateRecord,
    VatOrderTotalsRecord,
)
from app.modules.admin_reporting.service import AdminReportingService
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.catalogue.models import PricingUnit
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.unit.test_admin_reporting_service import (
    _FakeUoW,
    _MemoryReportingRepo,
    _MemoryReportingState,
)


class _MemoryUsersAuthService:
    def __init__(self, users: dict[UUID, UserModel]) -> None:
        self._users = users

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        user = self._users[user_id]
        return AuthenticatedUserResponse(
            id=user.id,
            email=user.email,
            role=UserRole(user.role),
            is_active=user.is_active,
            email_verified_at=None,
            created_at=user.created_at,
        )


def _build_api_app(
    state: _MemoryReportingState, users: dict[UUID, UserModel]
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    service = AdminReportingService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        repo_factory=lambda _s: _MemoryReportingRepo(state),
        clock=lambda: state.now,
    )
    app.dependency_overrides[get_admin_reporting_service] = lambda: service
    app.dependency_overrides[get_auth_service] = lambda: _MemoryUsersAuthService(users)
    return app, settings


@pytest.mark.api
async def test_admin_reporting_rbac_and_formats(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    today_utc = now.date()
    state = _MemoryReportingState(now=now)
    state.low_stock_rows = [
        LowStockRowRecord(
            product_id=uuid4(),
            sku="OAT-1L",
            barcode="539000900001",
            product_name="Barista Oat Drink 1L",
            category_id=uuid4(),
            category_name="Dairy Alternatives",
            pricing_unit=PricingUnit.UNIT,
            unit_display_label="1L",
            is_active=True,
            on_hand_qty=Decimal("2.000"),
            reserved_qty=Decimal("1.000"),
            low_stock_threshold=Decimal("5.000"),
            updated_at=now,
        )
    ]
    state.daily_orders = [
        DailyOrderAggregateRecord(
            day=today_utc,
            order_count=2,
            cancelled_order_count=0,
            merchandise_gross_incl_vat=Decimal("24.60"),
            discount_total=Decimal("0.00"),
            delivery_fee_total=Decimal("4.99"),
            deposit_total=Decimal("0.30"),
            vat_total=Decimal("5.53"),
            gross_sales_incl_vat=Decimal("29.89"),
        )
    ]
    state.daily_refunds = [
        DailyRefundAggregateRecord(
            day=today_utc,
            refund_count=1,
            refunded_total=Decimal("4.00"),
        )
    ]
    state.vat_merchandise = [
        VatMerchandiseAggregateRecord(
            tax_category_code="STANDARD_23",
            vat_rate=Decimal("0.2300"),
            order_count=2,
            line_count=2,
            gross_incl_vat=Decimal("24.60"),
            vat_amount=Decimal("4.60"),
            deposit_amount=Decimal("0.30"),
        )
    ]
    state.vat_order_totals = VatOrderTotalsRecord(
        settled_order_count=2,
        cancelled_settled_order_count=0,
        delivery_order_count=1,
        drs_order_count=1,
        delivery_fee_incl_vat=Decimal("4.99"),
        delivery_fee_vat=Decimal("0.93"),
        deposit_total=Decimal("0.30"),
        vat_total=Decimal("5.53"),
        gross_orders_total=Decimal("29.89"),
    )
    state.refunds_total = Decimal("4.00")

    users: dict[UUID, UserModel] = {}
    tokens: dict[UserRole, str] = {}
    app, settings = _build_api_app(state, users)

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
        users[user.id] = user
        tokens[role] = create_access_token(
            subject=str(user.id), role=role, settings=settings, now=now
        )

    endpoints = [
        "/api/v1/admin/reports/low-stock",
        f"/api/v1/admin/reports/daily-sales?from={today_utc.isoformat()}&to={today_utc.isoformat()}",
        f"/api/v1/admin/reports/vat-summary?from={today_utc.isoformat()}&to={today_utc.isoformat()}",
    ]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for ep in endpoints:
            assert (await client.get(ep)).status_code == 401
            assert (
                await client.get(
                    ep, headers={"Authorization": f"Bearer {tokens[UserRole.CUSTOMER]}"}
                )
            ).status_code == 403
            assert (
                await client.get(
                    ep, headers={"Authorization": f"Bearer {tokens[UserRole.PICKER_STAFF]}"}
                )
            ).status_code == 403

        mgr_headers = {"Authorization": f"Bearer {tokens[UserRole.STORE_MANAGER]}"}
        admin_headers = {"Authorization": f"Bearer {tokens[UserRole.ADMIN]}"}

        low_json = await client.get("/api/v1/admin/reports/low-stock", headers=mgr_headers)
        assert low_json.status_code == 200
        assert low_json.json()["items"][0]["shortfall_qty"] == "4.000"

        low_csv = await client.get(
            "/api/v1/admin/reports/low-stock?format=csv", headers=admin_headers
        )
        assert low_csv.status_code == 200
        assert "text/csv" in low_csv.headers["content-type"]
        assert "OAT-1L,Barista Oat Drink 1L" in low_csv.text

        daily_resp = await client.get(
            f"/api/v1/admin/reports/daily-sales?from={today_utc.isoformat()}&to={today_utc.isoformat()}",
            headers=mgr_headers,
        )
        assert daily_resp.status_code == 200
        assert daily_resp.json()["totals"]["net_sales_incl_vat"] == "25.89"

        vat_json = await client.get(
            f"/api/v1/admin/reports/vat-summary?from={today_utc.isoformat()}&to={today_utc.isoformat()}",
            headers=mgr_headers,
        )
        assert vat_json.status_code == 200
        assert vat_json.json()["totals"]["vat_total"] == "5.53"
        assert vat_json.json()["totals"]["drs_deposit_total"] == "0.30"

        vat_csv = await client.get(
            (
                f"/api/v1/admin/reports/vat-summary"
                f"?from={today_utc.isoformat()}&to={today_utc.isoformat()}&format=csv"
            ),
            headers=admin_headers,
        )
        assert vat_csv.status_code == 200
        assert "text/csv" in vat_csv.headers["content-type"]
        assert (
            f"irish-vat-summary-{today_utc.isoformat()}-to-{today_utc.isoformat()}.csv"
            in vat_csv.headers["content-disposition"]
        )
        assert "STANDARD_23" in vat_csv.text

        bad_range = await client.get(
            (
                f"/api/v1/admin/reports/daily-sales"
                f"?from={(today_utc + timedelta(days=1)).isoformat()}&to={today_utc.isoformat()}"
            ),
            headers=mgr_headers,
        )
        assert bad_range.status_code == 422
        assert bad_range.json()["error"]["code"] == "INVALID_DATE_RANGE"

        monkeypatch.setattr(reporting_service_module, "_MAX_LOW_STOCK_EXPORT_ROWS", 0)
        too_large = await client.get(
            "/api/v1/admin/reports/low-stock?format=csv", headers=mgr_headers
        )
        assert too_large.status_code == 422
        assert too_large.json()["error"]["code"] == "REPORT_EXPORT_TOO_LARGE"
