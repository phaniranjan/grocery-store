from datetime import UTC, date, datetime
from decimal import Decimal
from types import TracebackType
from uuid import uuid4

import pytest
from app.core.exceptions import ValidationDomainError
from app.modules.admin_reporting import service as reporting_service_module
from app.modules.admin_reporting.repository import (
    DailyOrderAggregateRecord,
    DailyRefundAggregateRecord,
    LowStockCountsRecord,
    LowStockRowRecord,
    VatMerchandiseAggregateRecord,
    VatOrderTotalsRecord,
)
from app.modules.admin_reporting.service import AdminReportingService
from app.modules.catalogue.models import PricingUnit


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


class _MemoryReportingState:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.low_stock_rows: list[LowStockRowRecord] = []
        self.daily_orders: list[DailyOrderAggregateRecord] = []
        self.daily_refunds: list[DailyRefundAggregateRecord] = []
        self.vat_merchandise: list[VatMerchandiseAggregateRecord] = []
        self.vat_order_totals = VatOrderTotalsRecord(
            settled_order_count=0,
            cancelled_settled_order_count=0,
            delivery_order_count=0,
            drs_order_count=0,
            delivery_fee_incl_vat=Decimal("0.00"),
            delivery_fee_vat=Decimal("0.00"),
            deposit_total=Decimal("0.00"),
            vat_total=Decimal("0.00"),
            gross_orders_total=Decimal("0.00"),
        )
        self.refunds_total = Decimal("0.00")


class _MemoryReportingRepo:
    def __init__(self, state: _MemoryReportingState) -> None:
        self._state = state

    async def get_low_stock_counts(self) -> LowStockCountsRecord:
        low_rows = [
            r
            for r in self._state.low_stock_rows
            if max(Decimal("0.000"), r.on_hand_qty - r.reserved_qty) <= r.low_stock_threshold
        ]
        return LowStockCountsRecord(
            total_low_stock=len(low_rows),
            active_low_stock_count=sum(1 for r in low_rows if r.is_active),
            inactive_low_stock_count=sum(1 for r in low_rows if not r.is_active),
            out_of_stock_count=sum(
                1
                for r in low_rows
                if max(Decimal("0.000"), r.on_hand_qty - r.reserved_qty) <= Decimal("0.000")
            ),
        )

    async def list_low_stock_items(
        self,
        *,
        q: str | None,
        out_of_stock_only: bool,
        include_inactive: bool,
        limit: int,
        offset: int,
    ) -> tuple[list[LowStockRowRecord], int]:
        needle = q.strip().lower() if q else ""
        filtered: list[LowStockRowRecord] = []
        for row in self._state.low_stock_rows:
            avail = max(Decimal("0.000"), row.on_hand_qty - row.reserved_qty)
            if avail > row.low_stock_threshold:
                continue
            if not include_inactive and not row.is_active:
                continue
            if out_of_stock_only and avail > Decimal("0.000"):
                continue
            if needle and (
                needle not in row.sku.lower()
                and needle not in row.product_name.lower()
                and needle not in (row.barcode or "").lower()
                and needle not in row.category_name.lower()
            ):
                continue
            filtered.append(row)
        filtered.sort(
            key=lambda r: (
                r.on_hand_qty - r.reserved_qty,
                -(r.low_stock_threshold - (r.on_hand_qty - r.reserved_qty)),
                r.product_name,
                r.sku,
            )
        )
        return filtered[offset : offset + limit], len(filtered)

    async def list_daily_order_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[DailyOrderAggregateRecord]:
        return [
            row
            for row in self._state.daily_orders
            if period_start.date() <= row.day < period_end.date()
        ]

    async def list_daily_refund_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[DailyRefundAggregateRecord]:
        return [
            row
            for row in self._state.daily_refunds
            if period_start.date() <= row.day < period_end.date()
        ]

    async def list_vat_merchandise_aggregates(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> list[VatMerchandiseAggregateRecord]:
        _ = period_start, period_end
        return list(self._state.vat_merchandise)

    async def get_vat_order_totals(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> VatOrderTotalsRecord:
        _ = period_start, period_end
        return self._state.vat_order_totals

    async def get_succeeded_refunds_total(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
    ) -> Decimal:
        _ = period_start, period_end
        return self._state.refunds_total


def _build_service(state: _MemoryReportingState) -> AdminReportingService:
    return AdminReportingService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        repo_factory=lambda _s: _MemoryReportingRepo(state),
        clock=lambda: state.now,
    )


def _make_low_stock_row(
    *,
    sku: str,
    name: str,
    category: str,
    on_hand: str,
    reserved: str,
    threshold: str,
    is_active: bool = True,
    now: datetime,
) -> LowStockRowRecord:
    return LowStockRowRecord(
        product_id=uuid4(),
        sku=sku,
        barcode=None,
        product_name=name,
        category_id=uuid4(),
        category_name=category,
        pricing_unit=PricingUnit.UNIT,
        unit_display_label="1 pack",
        is_active=is_active,
        on_hand_qty=Decimal(on_hand),
        reserved_qty=Decimal(reserved),
        low_stock_threshold=Decimal(threshold),
        updated_at=now,
    )


@pytest.mark.unit
async def test_low_stock_report_filtering_shortfall_and_csv_export_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    state = _MemoryReportingState(now=now)
    state.low_stock_rows = [
        _make_low_stock_row(
            sku="MILK-1L",
            name="Whole Milk 1L",
            category="Dairy",
            on_hand="3.000",
            reserved="1.000",
            threshold="6.000",
            now=now,
        ),
        _make_low_stock_row(
            sku="HONEY-0",
            name="Irish Heather Honey",
            category="Pantry",
            on_hand="1.000",
            reserved="1.000",
            threshold="4.000",
            now=now,
        ),
        _make_low_stock_row(
            sku="OLD-JAM",
            name="Seasonal Jam",
            category="Pantry",
            on_hand="0.000",
            reserved="0.000",
            threshold="3.000",
            is_active=False,
            now=now,
        ),
        _make_low_stock_row(
            sku="PLENTY-OAT",
            name="Porridge Oats",
            category="Pantry",
            on_hand="30.000",
            reserved="0.000",
            threshold="5.000",
            now=now,
        ),
    ]
    service = _build_service(state)

    active_report = await service.get_low_stock_report()
    assert active_report.total == 2
    assert active_report.summary.total_low_stock == 3
    assert active_report.summary.active_low_stock_count == 2
    assert active_report.summary.inactive_low_stock_count == 1
    assert active_report.summary.out_of_stock_count == 2
    assert [i.sku for i in active_report.items] == ["HONEY-0", "MILK-1L"]
    assert active_report.items[0].available_qty == Decimal("0.000")
    assert active_report.items[0].shortfall_qty == Decimal("4.000")
    assert active_report.items[0].in_stock is False
    assert active_report.items[1].shortfall_qty == Decimal("4.000")

    with_inactive = await service.get_low_stock_report(include_inactive=True, q="Pantry")
    assert [i.sku for i in with_inactive.items] == ["HONEY-0", "OLD-JAM"]

    csv_text = await service.export_low_stock_csv(out_of_stock_only=True)
    lines = csv_text.splitlines()
    assert lines[0].startswith("sku,product_name,category,")
    assert len(lines) == 2
    assert (
        "HONEY-0,Irish Heather Honey,Pantry,UNIT,1.000,1.000,0.000,4.000,4.000,OUT_OF_STOCK,true"
        in lines[1]
    )

    monkeypatch.setattr(reporting_service_module, "_MAX_LOW_STOCK_EXPORT_ROWS", 1)
    with pytest.raises(ValidationDomainError, match="Apply filters before exporting") as exc:
        await service.export_low_stock_csv()
    assert exc.value.code == "REPORT_EXPORT_TOO_LARGE"


@pytest.mark.unit
async def test_daily_sales_and_vat_summary_reconciliation_and_date_validation() -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    state = _MemoryReportingState(now=now)
    state.daily_orders = [
        DailyOrderAggregateRecord(
            day=date(2026, 12, 5),
            order_count=3,
            cancelled_order_count=1,
            merchandise_gross_incl_vat=Decimal("50.00"),
            discount_total=Decimal("5.00"),
            delivery_fee_total=Decimal("4.99"),
            deposit_total=Decimal("0.60"),
            vat_total=Decimal("5.43"),
            gross_sales_incl_vat=Decimal("50.59"),
        ),
        DailyOrderAggregateRecord(
            day=date(2026, 12, 7),
            order_count=2,
            cancelled_order_count=0,
            merchandise_gross_incl_vat=Decimal("30.00"),
            discount_total=Decimal("0.00"),
            delivery_fee_total=Decimal("0.00"),
            deposit_total=Decimal("0.30"),
            vat_total=Decimal("2.30"),
            gross_sales_incl_vat=Decimal("30.30"),
        ),
    ]
    state.daily_refunds = [
        DailyRefundAggregateRecord(
            day=date(2026, 12, 6),
            refund_count=1,
            refunded_total=Decimal("12.00"),
        )
    ]
    state.vat_merchandise = [
        VatMerchandiseAggregateRecord(
            tax_category_code="STANDARD_23",
            vat_rate=Decimal("0.2300"),
            order_count=4,
            line_count=5,
            gross_incl_vat=Decimal("48.00"),
            vat_amount=Decimal("8.98"),
            deposit_amount=Decimal("0.90"),
        ),
        VatMerchandiseAggregateRecord(
            tax_category_code="ZERO_0",
            vat_rate=Decimal("0.0000"),
            order_count=3,
            line_count=4,
            gross_incl_vat=Decimal("27.00"),
            vat_amount=Decimal("0.00"),
            deposit_amount=Decimal("0.00"),
        ),
    ]
    state.vat_order_totals = VatOrderTotalsRecord(
        settled_order_count=5,
        cancelled_settled_order_count=1,
        delivery_order_count=1,
        drs_order_count=3,
        delivery_fee_incl_vat=Decimal("4.99"),
        delivery_fee_vat=Decimal("0.93"),
        deposit_total=Decimal("0.90"),
        vat_total=Decimal("9.91"),
        gross_orders_total=Decimal("80.89"),
    )
    state.refunds_total = Decimal("12.00")

    service = _build_service(state)

    with pytest.raises(ValidationDomainError, match="not be after end date"):
        await service.get_daily_sales_report(
            date_from=date(2026, 12, 8),
            date_to=date(2026, 12, 7),
        )
    with pytest.raises(ValidationDomainError, match="cannot exceed 93 days"):
        await service.get_vat_summary_report(
            date_from=date(2026, 1, 1),
            date_to=date(2026, 6, 1),
        )

    daily = await service.get_daily_sales_report(
        date_from=date(2026, 12, 5),
        date_to=date(2026, 12, 7),
    )
    assert [r.date for r in daily.rows] == [
        date(2026, 12, 5),
        date(2026, 12, 6),
        date(2026, 12, 7),
    ]
    assert daily.rows[1].order_count == 0
    assert daily.rows[1].refunded_total == Decimal("12.00")
    assert daily.rows[1].net_sales_incl_vat == Decimal("-12.00")
    assert daily.totals.order_count == 5
    assert daily.totals.cancelled_order_count == 1
    assert daily.totals.gross_sales_incl_vat == Decimal("80.89")
    assert daily.totals.refunded_total == Decimal("12.00")
    assert daily.totals.net_sales_incl_vat == Decimal("68.89")

    vat_report = await service.get_vat_summary_report(
        date_from=date(2026, 12, 5),
        date_to=date(2026, 12, 7),
    )
    assert [b.bucket_code for b in vat_report.buckets] == [
        "STANDARD_23",
        "ZERO_0",
        "DELIVERY_FEE",
        "DRS_DEPOSIT",
    ]
    assert vat_report.totals.gross_orders_total == Decimal("80.89")
    assert vat_report.totals.vat_total == Decimal("9.91")
    assert vat_report.totals.net_excl_vat_total == Decimal("70.98")
    assert vat_report.totals.net_settled_after_refunds == Decimal("68.89")

    csv_text = service.format_vat_summary_csv(vat_report)
    assert "STANDARD_23,Products · STANDARD_23,0.2300,4,5,39.02,8.98,48.00" in csv_text
    assert "DRS_DEPOSIT,Re-turn DRS Deposits (0% VAT),0.0000,3,3,0.90,0.00,0.90" in csv_text
    assert "NET_SETTLED_AFTER_REFUNDS" in csv_text
    assert ",68.89" in csv_text
