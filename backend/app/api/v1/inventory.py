from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile, status

from app.api.v1.catalogue import _extract_request_context
from app.modules.auth.dependencies import require_picker_staff, require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.inventory.dependencies import get_inventory_service
from app.modules.inventory.models import InventoryMovementReason
from app.modules.inventory.schemas import (
    BulkInventoryImportResponse,
    InventoryAdjustmentRequest,
    InventoryAdjustmentResponse,
    InventoryListResponse,
    InventoryMovementListResponse,
)
from app.modules.inventory.service import _MAX_CSV_BYTES, InventoryService

admin_router = APIRouter(prefix="/api/v1/admin", tags=["admin-inventory"])


@admin_router.get(
    "/inventory",
    response_model=InventoryListResponse,
    status_code=status.HTTP_200_OK,
    summary="List stock levels, reserved counts, and low-stock flags",
)
async def list_inventory(
    _: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    inventory_service: Annotated[InventoryService, Depends(get_inventory_service)],
    q: Annotated[str | None, Query(max_length=200)] = None,
    low_stock_only: Annotated[bool, Query()] = False,
    out_of_stock_only: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InventoryListResponse:
    return await inventory_service.list_inventory(
        q=q,
        low_stock_only=low_stock_only,
        out_of_stock_only=out_of_stock_only,
        limit=limit,
        offset=offset,
    )


@admin_router.get(
    "/inventory/export",
    status_code=status.HTTP_200_OK,
    summary="Export store inventory stock-take template CSV",
    responses={200: {"content": {"text/csv": {}}}},
)
async def export_inventory_csv(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    inventory_service: Annotated[InventoryService, Depends(get_inventory_service)],
    q: Annotated[str | None, Query(max_length=200)] = None,
    low_stock_only: Annotated[bool, Query()] = False,
    out_of_stock_only: Annotated[bool, Query()] = False,
) -> Response:
    csv_body = await inventory_service.export_inventory_csv(
        q=q,
        low_stock_only=low_stock_only,
        out_of_stock_only=out_of_stock_only,
    )
    return Response(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="inventory-stock-take.csv"',
            "Cache-Control": "no-store",
        },
    )


@admin_router.post(
    "/inventory/{product_id}/adjust",
    response_model=InventoryAdjustmentResponse,
    status_code=status.HTTP_200_OK,
    summary="Manually adjust product stock balance or low-stock threshold",
)
async def adjust_inventory(
    request: Request,
    product_id: UUID,
    payload: InventoryAdjustmentRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    inventory_service: Annotated[InventoryService, Depends(get_inventory_service)],
) -> InventoryAdjustmentResponse:
    ip_address, request_id = _extract_request_context(request)
    return await inventory_service.adjust_inventory(
        product_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "/inventory/bulk-import",
    response_model=BulkInventoryImportResponse,
    status_code=status.HTTP_200_OK,
    summary="Atomically import stock-take counts from a UTF-8 CSV file",
)
async def bulk_import_inventory(
    request: Request,
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    inventory_service: Annotated[InventoryService, Depends(get_inventory_service)],
) -> BulkInventoryImportResponse:
    try:
        raw_bytes = await file.read(_MAX_CSV_BYTES + 1)
    finally:
        await file.close()
    ip_address, request_id = _extract_request_context(request)
    return await inventory_service.bulk_import_csv(
        raw_bytes,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.get(
    "/inventory/{product_id}/movements",
    response_model=InventoryMovementListResponse,
    status_code=status.HTTP_200_OK,
    summary="View paginated stock movement ledger for a product",
)
async def list_inventory_movements(
    product_id: UUID,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    inventory_service: Annotated[InventoryService, Depends(get_inventory_service)],
    reason: Annotated[InventoryMovementReason | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InventoryMovementListResponse:
    return await inventory_service.list_movements(
        product_id,
        reason=reason,
        limit=limit,
        offset=offset,
    )
