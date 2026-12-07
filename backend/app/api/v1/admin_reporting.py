from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.modules.admin_reporting.dependencies import get_admin_reporting_service
from app.modules.admin_reporting.schemas import (
    DailySalesReportResponse,
    LowStockReportResponse,
    ReportOutputFormat,
    VatSummaryReportResponse,
)
from app.modules.admin_reporting.service import AdminReportingService
from app.modules.auth.dependencies import require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse

reports_admin_router = APIRouter(prefix="/api/v1/admin/reports", tags=["admin-reports"])


@reports_admin_router.get(
    "/low-stock",
    response_model=LowStockReportResponse,
    status_code=status.HTTP_200_OK,
    summary="List products at or below low_stock_threshold (STORE_MANAGER+)",
    responses={200: {"content": {"text/csv": {}}}},
)
async def get_low_stock_report(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[AdminReportingService, Depends(get_admin_reporting_service)],
    q: Annotated[str | None, Query(max_length=200)] = None,
    out_of_stock_only: Annotated[bool, Query()] = False,
    include_inactive: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    output_format: Annotated[ReportOutputFormat, Query(alias="format")] = ReportOutputFormat.JSON,
) -> LowStockReportResponse | Response:
    if output_format == ReportOutputFormat.CSV:
        csv_body = await service.export_low_stock_csv(
            q=q,
            out_of_stock_only=out_of_stock_only,
            include_inactive=include_inactive,
        )
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="low-stock-report.csv"',
                "Cache-Control": "no-store",
            },
        )
    return await service.get_low_stock_report(
        q=q,
        out_of_stock_only=out_of_stock_only,
        include_inactive=include_inactive,
        limit=limit,
        offset=offset,
    )


@reports_admin_router.get(
    "/daily-sales",
    response_model=DailySalesReportResponse,
    status_code=status.HTTP_200_OK,
    summary="Daily settled order counts, gross sales, discounts, VAT, DRS, and refunds",
)
async def get_daily_sales_report(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[AdminReportingService, Depends(get_admin_reporting_service)],
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
) -> DailySalesReportResponse:
    return await service.get_daily_sales_report(
        date_from=date_from,
        date_to=date_to,
    )


@reports_admin_router.get(
    "/vat-summary",
    response_model=VatSummaryReportResponse,
    status_code=status.HTTP_200_OK,
    summary="Irish VAT and DRS summary report (format=json|csv, STORE_MANAGER+)",
    responses={200: {"content": {"text/csv": {}}}},
)
async def get_vat_summary_report(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[AdminReportingService, Depends(get_admin_reporting_service)],
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
    output_format: Annotated[ReportOutputFormat, Query(alias="format")] = ReportOutputFormat.JSON,
) -> VatSummaryReportResponse | Response:
    report = await service.get_vat_summary_report(
        date_from=date_from,
        date_to=date_to,
    )
    if output_format == ReportOutputFormat.CSV:
        csv_body = service.format_vat_summary_csv(report)
        filename = (
            f"irish-vat-summary-{report.date_from.isoformat()}-to-{report.date_to.isoformat()}.csv"
        )
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )
    return report
