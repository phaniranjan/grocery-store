import csv
import io
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from app.core.exceptions import ValidationDomainError
from app.core.money import ZERO_EUR, quantize_eur
from app.core.uow import UnitOfWork
from app.modules.admin_reporting.repository import (
    AdminReportingRepository,
    LowStockRowRecord,
    SqlAlchemyAdminReportingRepository,
)
from app.modules.admin_reporting.schemas import (
    DailySalesReportResponse,
    DailySalesRow,
    DailySalesTotals,
    LowStockReportItem,
    LowStockReportResponse,
    LowStockSummary,
    VatBucketReportRow,
    VatSummaryReportResponse,
    VatSummaryTotals,
)

_QTY_SCALE = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")
_VAT_RATE_SCALE = Decimal("0.0001")
_MAX_REPORT_WINDOW_DAYS = 93
_DEFAULT_REPORT_LOOKBACK_DAYS = 6
_MAX_LOW_STOCK_EXPORT_ROWS = 10_000


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _resolve_date_window(
    *,
    date_from: date | None,
    date_to: date | None,
    now: datetime,
) -> tuple[date, date, datetime, datetime]:
    today_utc = now.astimezone(UTC).date()
    resolved_to = date_to or today_utc
    resolved_from = date_from or (resolved_to - timedelta(days=_DEFAULT_REPORT_LOOKBACK_DAYS))

    if resolved_from > resolved_to:
        raise ValidationDomainError(
            "Report start date must not be after end date.",
            code="INVALID_DATE_RANGE",
            details=[{"from": resolved_from.isoformat(), "to": resolved_to.isoformat()}],
        )

    span_days = (resolved_to - resolved_from).days + 1
    if span_days > _MAX_REPORT_WINDOW_DAYS:
        raise ValidationDomainError(
            f"Report date window cannot exceed {_MAX_REPORT_WINDOW_DAYS} days.",
            code="INVALID_DATE_RANGE",
            details=[
                {
                    "from": resolved_from.isoformat(),
                    "to": resolved_to.isoformat(),
                    "max_days": _MAX_REPORT_WINDOW_DAYS,
                }
            ],
        )

    period_start = datetime.combine(resolved_from, time.min, tzinfo=UTC)
    period_end = datetime.combine(resolved_to + timedelta(days=1), time.min, tzinfo=UTC)
    return resolved_from, resolved_to, period_start, period_end


def _to_low_stock_item(row: LowStockRowRecord) -> LowStockReportItem:
    on_hand = row.on_hand_qty.quantize(_QTY_SCALE)
    reserved = row.reserved_qty.quantize(_QTY_SCALE)
    threshold = row.low_stock_threshold.quantize(_QTY_SCALE)
    available = max(_ZERO_QTY, (on_hand - reserved).quantize(_QTY_SCALE))
    shortfall = max(_ZERO_QTY, (threshold - available).quantize(_QTY_SCALE))
    return LowStockReportItem(
        product_id=row.product_id,
        sku=row.sku,
        barcode=row.barcode,
        product_name=row.product_name,
        category_id=row.category_id,
        category_name=row.category_name,
        pricing_unit=row.pricing_unit,
        unit_display_label=row.unit_display_label,
        is_active=row.is_active,
        on_hand_qty=on_hand,
        reserved_qty=reserved,
        available_qty=available,
        low_stock_threshold=threshold,
        shortfall_qty=shortfall,
        in_stock=available > _ZERO_QTY,
        updated_at=row.updated_at,
    )


class AdminReportingService:
    """Actionable store-manager reporting service over live inventory, orders, and ledger."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        repo_factory: Callable[
            [Any], AdminReportingRepository
        ] = SqlAlchemyAdminReportingRepository,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._clock = clock

    async def get_low_stock_report(
        self,
        *,
        q: str | None = None,
        out_of_stock_only: bool = False,
        include_inactive: bool = False,
        limit: int = 25,
        offset: int = 0,
    ) -> LowStockReportResponse:
        """Return paginated low-stock replenishment SKUs ordered by urgency."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            counts = await repo.get_low_stock_counts()
            rows, total = await repo.list_low_stock_items(
                q=q,
                out_of_stock_only=out_of_stock_only,
                include_inactive=include_inactive,
                limit=limit,
                offset=offset,
            )

        return LowStockReportResponse(
            items=[_to_low_stock_item(row) for row in rows],
            summary=LowStockSummary(
                total_low_stock=counts.total_low_stock,
                active_low_stock_count=counts.active_low_stock_count,
                inactive_low_stock_count=counts.inactive_low_stock_count,
                out_of_stock_count=counts.out_of_stock_count,
            ),
            total=total,
            limit=limit,
            offset=offset,
        )

    async def export_low_stock_csv(
        self,
        *,
        q: str | None = None,
        out_of_stock_only: bool = False,
        include_inactive: bool = False,
    ) -> str:
        """Export matching low-stock replenishment items as UTF-8 CSV."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_low_stock_items(
                q=q,
                out_of_stock_only=out_of_stock_only,
                include_inactive=include_inactive,
                limit=_MAX_LOW_STOCK_EXPORT_ROWS,
                offset=0,
            )
            if total > _MAX_LOW_STOCK_EXPORT_ROWS:
                raise ValidationDomainError(
                    f"Low-stock export matches {total} SKUs, exceeding the "
                    f"{_MAX_LOW_STOCK_EXPORT_ROWS:,}-row export limit. Apply filters before "
                    "exporting.",
                    code="REPORT_EXPORT_TOO_LARGE",
                    details=[{"total": total, "max_rows": _MAX_LOW_STOCK_EXPORT_ROWS}],
                )

        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(
            [
                "sku",
                "product_name",
                "category",
                "pricing_unit",
                "on_hand_qty",
                "reserved_qty",
                "available_qty",
                "low_stock_threshold",
                "shortfall_qty",
                "stock_status",
                "active",
            ]
        )
        for row in rows:
            item = _to_low_stock_item(row)
            writer.writerow(
                [
                    item.sku,
                    item.product_name,
                    item.category_name,
                    item.pricing_unit.value,
                    str(item.on_hand_qty),
                    str(item.reserved_qty),
                    str(item.available_qty),
                    str(item.low_stock_threshold),
                    str(item.shortfall_qty),
                    "IN_STOCK" if item.in_stock else "OUT_OF_STOCK",
                    "true" if item.is_active else "false",
                ]
            )
        return output.getvalue()

    async def get_daily_sales_report(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> DailySalesReportResponse:
        """Return day-by-day settled order revenue, discounts, VAT, DRS, and refunds."""
        resolved_from, resolved_to, period_start, period_end = _resolve_date_window(
            date_from=date_from,
            date_to=date_to,
            now=self._clock(),
        )

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order_aggs = await repo.list_daily_order_aggregates(
                period_start=period_start,
                period_end=period_end,
            )
            refund_aggs = await repo.list_daily_refund_aggregates(
                period_start=period_start,
                period_end=period_end,
            )

        orders_by_day = {agg.day: agg for agg in order_aggs}
        refunds_by_day = {agg.day: agg for agg in refund_aggs}

        rows: list[DailySalesRow] = []
        tot_orders = 0
        tot_cancelled = 0
        tot_merch = ZERO_EUR
        tot_discount = ZERO_EUR
        tot_delivery = ZERO_EUR
        tot_deposit = ZERO_EUR
        tot_vat = ZERO_EUR
        tot_gross = ZERO_EUR
        tot_refund_count = 0
        tot_refunded = ZERO_EUR

        cursor = resolved_from
        while cursor <= resolved_to:
            o = orders_by_day.get(cursor)
            r = refunds_by_day.get(cursor)
            order_count = o.order_count if o is not None else 0
            cancelled_count = o.cancelled_order_count if o is not None else 0
            merch = quantize_eur(o.merchandise_gross_incl_vat) if o is not None else ZERO_EUR
            discount = quantize_eur(o.discount_total) if o is not None else ZERO_EUR
            delivery = quantize_eur(o.delivery_fee_total) if o is not None else ZERO_EUR
            deposit = quantize_eur(o.deposit_total) if o is not None else ZERO_EUR
            vat = quantize_eur(o.vat_total) if o is not None else ZERO_EUR
            gross = quantize_eur(o.gross_sales_incl_vat) if o is not None else ZERO_EUR
            refund_count = r.refund_count if r is not None else 0
            refunded = quantize_eur(r.refunded_total) if r is not None else ZERO_EUR
            net = quantize_eur(gross - refunded)

            rows.append(
                DailySalesRow(
                    date=cursor,
                    order_count=order_count,
                    cancelled_order_count=cancelled_count,
                    merchandise_gross_incl_vat=merch,
                    discount_total=discount,
                    delivery_fee_total=delivery,
                    deposit_total=deposit,
                    vat_total=vat,
                    gross_sales_incl_vat=gross,
                    refund_count=refund_count,
                    refunded_total=refunded,
                    net_sales_incl_vat=net,
                )
            )

            tot_orders += order_count
            tot_cancelled += cancelled_count
            tot_merch += merch
            tot_discount += discount
            tot_delivery += delivery
            tot_deposit += deposit
            tot_vat += vat
            tot_gross += gross
            tot_refund_count += refund_count
            tot_refunded += refunded
            cursor += timedelta(days=1)

        return DailySalesReportResponse(
            date_from=resolved_from,
            date_to=resolved_to,
            rows=rows,
            totals=DailySalesTotals(
                order_count=tot_orders,
                cancelled_order_count=tot_cancelled,
                merchandise_gross_incl_vat=quantize_eur(tot_merch),
                discount_total=quantize_eur(tot_discount),
                delivery_fee_total=quantize_eur(tot_delivery),
                deposit_total=quantize_eur(tot_deposit),
                vat_total=quantize_eur(tot_vat),
                gross_sales_incl_vat=quantize_eur(tot_gross),
                refund_count=tot_refund_count,
                refunded_total=quantize_eur(tot_refunded),
                net_sales_incl_vat=quantize_eur(tot_gross - tot_refunded),
            ),
        )

    async def get_vat_summary_report(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> VatSummaryReportResponse:
        """Compute Irish VAT and Re-turn DRS breakdown reconciling to settled order totals."""
        resolved_from, resolved_to, period_start, period_end = _resolve_date_window(
            date_from=date_from,
            date_to=date_to,
            now=self._clock(),
        )

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            merch_aggs = await repo.list_vat_merchandise_aggregates(
                period_start=period_start,
                period_end=period_end,
            )
            order_totals = await repo.get_vat_order_totals(
                period_start=period_start,
                period_end=period_end,
            )
            refunded_total = quantize_eur(
                await repo.get_succeeded_refunds_total(
                    period_start=period_start,
                    period_end=period_end,
                )
            )

        buckets: list[VatBucketReportRow] = []
        merchandise_net_incl_vat = ZERO_EUR
        for agg in merch_aggs:
            gross = quantize_eur(agg.gross_incl_vat)
            vat = quantize_eur(agg.vat_amount)
            net_excl = quantize_eur(gross - vat)
            rate = agg.vat_rate.quantize(_VAT_RATE_SCALE)
            merchandise_net_incl_vat += gross
            buckets.append(
                VatBucketReportRow(
                    bucket_code=agg.tax_category_code,
                    bucket_label=f"Products · {agg.tax_category_code}",
                    vat_rate=rate,
                    order_count=agg.order_count,
                    line_count=agg.line_count,
                    net_excl_vat=net_excl,
                    vat_amount=vat,
                    gross_incl_vat=gross,
                )
            )

        delivery_incl = quantize_eur(order_totals.delivery_fee_incl_vat)
        delivery_vat = quantize_eur(order_totals.delivery_fee_vat)
        if delivery_incl > ZERO_EUR or delivery_vat > ZERO_EUR:
            buckets.append(
                VatBucketReportRow(
                    bucket_code="DELIVERY_FEE",
                    bucket_label="Delivery Fees",
                    vat_rate=None,
                    order_count=order_totals.delivery_order_count,
                    line_count=order_totals.delivery_order_count,
                    net_excl_vat=quantize_eur(delivery_incl - delivery_vat),
                    vat_amount=delivery_vat,
                    gross_incl_vat=delivery_incl,
                )
            )

        drs_total = quantize_eur(order_totals.deposit_total)
        if drs_total > ZERO_EUR:
            buckets.append(
                VatBucketReportRow(
                    bucket_code="DRS_DEPOSIT",
                    bucket_label="Re-turn DRS Deposits (0% VAT)",
                    vat_rate=Decimal("0.0000"),
                    order_count=order_totals.drs_order_count,
                    line_count=order_totals.drs_order_count,
                    net_excl_vat=drs_total,
                    vat_amount=ZERO_EUR,
                    gross_incl_vat=drs_total,
                )
            )

        gross_orders_total = quantize_eur(order_totals.gross_orders_total)
        vat_total = quantize_eur(order_totals.vat_total)
        net_excl_vat_total = quantize_eur(gross_orders_total - vat_total)
        return VatSummaryReportResponse(
            date_from=resolved_from,
            date_to=resolved_to,
            buckets=buckets,
            totals=VatSummaryTotals(
                settled_order_count=order_totals.settled_order_count,
                cancelled_settled_order_count=order_totals.cancelled_settled_order_count,
                merchandise_net_incl_vat=quantize_eur(merchandise_net_incl_vat),
                delivery_fee_incl_vat=delivery_incl,
                drs_deposit_total=drs_total,
                net_excl_vat_total=net_excl_vat_total,
                vat_total=vat_total,
                gross_orders_total=gross_orders_total,
                refunded_total=refunded_total,
                net_settled_after_refunds=quantize_eur(gross_orders_total - refunded_total),
            ),
        )

    @staticmethod
    def format_vat_summary_csv(report: VatSummaryReportResponse) -> str:
        """Render an Irish VAT & DRS summary report as UTF-8 CSV."""
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(
            [
                "period_from",
                "period_to",
                "bucket_code",
                "bucket_label",
                "vat_rate",
                "order_count",
                "line_count",
                "net_excl_vat_eur",
                "vat_amount_eur",
                "gross_incl_vat_eur",
            ]
        )
        for bucket in report.buckets:
            writer.writerow(
                [
                    report.date_from.isoformat(),
                    report.date_to.isoformat(),
                    bucket.bucket_code,
                    bucket.bucket_label,
                    f"{bucket.vat_rate:.4f}" if bucket.vat_rate is not None else "",
                    str(bucket.order_count),
                    str(bucket.line_count),
                    f"{bucket.net_excl_vat:.2f}",
                    f"{bucket.vat_amount:.2f}",
                    f"{bucket.gross_incl_vat:.2f}",
                ]
            )
        writer.writerow(
            [
                report.date_from.isoformat(),
                report.date_to.isoformat(),
                "TOTAL_SETTLED_ORDERS",
                "Total Settled Orders (Incl. Delivery & DRS)",
                "",
                str(report.totals.settled_order_count),
                "",
                f"{report.totals.net_excl_vat_total:.2f}",
                f"{report.totals.vat_total:.2f}",
                f"{report.totals.gross_orders_total:.2f}",
            ]
        )
        writer.writerow(
            [
                report.date_from.isoformat(),
                report.date_to.isoformat(),
                "TOTAL_REFUNDS_SUCCEEDED",
                "Succeeded Refunds in Period",
                "",
                "",
                "",
                "",
                "",
                f"-{report.totals.refunded_total:.2f}",
            ]
        )
        writer.writerow(
            [
                report.date_from.isoformat(),
                report.date_to.isoformat(),
                "NET_SETTLED_AFTER_REFUNDS",
                "Net Settled Revenue After Refunds",
                "",
                str(report.totals.settled_order_count),
                "",
                "",
                "",
                f"{report.totals.net_settled_after_refunds:.2f}",
            ]
        )
        return output.getvalue()
