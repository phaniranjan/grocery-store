from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status

from app.core.security import UserRole
from app.modules.auth.dependencies import require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.purchasing.dependencies import get_purchasing_service
from app.modules.purchasing.models import PurchaseOrderStatus
from app.modules.purchasing.schemas import (
    DraftPurchaseOrderFromLowStockRequest,
    GoodsReceiptCreateRequest,
    GoodsReceiptResultResponse,
    PurchaseOrderCancelRequest,
    PurchaseOrderCloseShortRequest,
    PurchaseOrderCreateRequest,
    PurchaseOrderDetailResponse,
    PurchaseOrderListResponse,
    PurchaseOrderUpdateRequest,
    SupplierCreateRequest,
    SupplierDetailResponse,
    SupplierListResponse,
    SupplierProductUpsertRequest,
    SupplierUpdateRequest,
)
from app.modules.purchasing.service import PurchasingService

suppliers_admin_router = APIRouter(
    prefix="/api/v1/admin/suppliers",
    tags=["admin-purchasing"],
)

purchase_orders_admin_router = APIRouter(
    prefix="/api/v1/admin/purchase-orders",
    tags=["admin-purchasing"],
)


def _request_meta(request: Request) -> tuple[str | None, str | None]:
    ip_address = request.client.host if request.client is not None else None
    request_id = getattr(request.state, "request_id", None) or request.headers.get("X-Request-ID")
    return ip_address, request_id


@suppliers_admin_router.get(
    "",
    response_model=SupplierListResponse,
    status_code=status.HTTP_200_OK,
    summary="List and search grocery suppliers (STORE_MANAGER+)",
)
async def list_suppliers(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
    q: Annotated[str | None, Query(max_length=100)] = None,
    active_only: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SupplierListResponse:
    return await service.list_suppliers(
        q=q,
        active_only=active_only,
        limit=limit,
        offset=offset,
    )


@suppliers_admin_router.post(
    "",
    response_model=SupplierDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a supplier (STORE_MANAGER+)",
)
async def create_supplier(
    request: Request,
    payload: SupplierCreateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> SupplierDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.create_supplier(
        payload,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@suppliers_admin_router.get(
    "/{supplier_id}",
    response_model=SupplierDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get supplier detail and mapped products (STORE_MANAGER+)",
)
async def get_supplier_detail(
    supplier_id: UUID,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> SupplierDetailResponse:
    return await service.get_supplier_detail(supplier_id)


@suppliers_admin_router.patch(
    "/{supplier_id}",
    response_model=SupplierDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Update supplier details or active status (STORE_MANAGER+)",
)
async def update_supplier(
    request: Request,
    supplier_id: UUID,
    payload: SupplierUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> SupplierDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.update_supplier(
        supplier_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@suppliers_admin_router.put(
    "/{supplier_id}/products",
    response_model=SupplierDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Map or update supplier-product cost and MOQ terms (STORE_MANAGER+)",
)
async def upsert_supplier_product(
    request: Request,
    supplier_id: UUID,
    payload: SupplierProductUpsertRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> SupplierDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.upsert_supplier_product(
        supplier_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@suppliers_admin_router.delete(
    "/{supplier_id}/products/{product_id}",
    response_model=SupplierDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Remove a product mapping from a supplier (STORE_MANAGER+)",
)
async def delete_supplier_product(
    request: Request,
    supplier_id: UUID,
    product_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> SupplierDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.delete_supplier_product(
        supplier_id,
        product_id,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@purchase_orders_admin_router.get(
    "",
    response_model=PurchaseOrderListResponse,
    status_code=status.HTTP_200_OK,
    summary="List and filter purchase orders (STORE_MANAGER+)",
)
async def list_purchase_orders(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
    status_filter: Annotated[PurchaseOrderStatus | None, Query(alias="status")] = None,
    supplier_id: Annotated[UUID | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PurchaseOrderListResponse:
    return await service.list_purchase_orders(
        status_filter=status_filter,
        supplier_id=supplier_id,
        q=q,
        limit=limit,
        offset=offset,
    )


@purchase_orders_admin_router.post(
    "",
    response_model=PurchaseOrderDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a DRAFT purchase order with cost snapshots (STORE_MANAGER+)",
)
async def create_purchase_order(
    request: Request,
    payload: PurchaseOrderCreateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> PurchaseOrderDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.create_purchase_order(
        payload,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@purchase_orders_admin_router.post(
    "/from-low-stock",
    response_model=PurchaseOrderDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate a DRAFT purchase order from low-stock items (STORE_MANAGER+)",
)
async def draft_purchase_order_from_low_stock(
    request: Request,
    payload: DraftPurchaseOrderFromLowStockRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> PurchaseOrderDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.draft_purchase_order_from_low_stock(
        payload,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@purchase_orders_admin_router.get(
    "/{po_id}",
    response_model=PurchaseOrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get full purchase order details and receipt history (STORE_MANAGER+)",
)
async def get_purchase_order_detail(
    po_id: UUID,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> PurchaseOrderDetailResponse:
    return await service.get_purchase_order_detail(po_id)


@purchase_orders_admin_router.patch(
    "/{po_id}",
    response_model=PurchaseOrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a DRAFT purchase order header or lines (STORE_MANAGER+)",
)
async def update_draft_purchase_order(
    request: Request,
    po_id: UUID,
    payload: PurchaseOrderUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> PurchaseOrderDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.update_draft_purchase_order(
        po_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@purchase_orders_admin_router.post(
    "/{po_id}/submit",
    response_model=PurchaseOrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Submit a DRAFT purchase order to the supplier (STORE_MANAGER+)",
)
async def submit_purchase_order(
    request: Request,
    po_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> PurchaseOrderDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.submit_purchase_order(
        po_id,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@purchase_orders_admin_router.post(
    "/{po_id}/cancel",
    response_model=PurchaseOrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel a DRAFT or unreceived SUBMITTED purchase order (STORE_MANAGER+)",
)
async def cancel_purchase_order(
    request: Request,
    po_id: UUID,
    payload: PurchaseOrderCancelRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> PurchaseOrderDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.cancel_purchase_order(
        po_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@purchase_orders_admin_router.post(
    "/{po_id}/receive",
    response_model=GoodsReceiptResultResponse,
    status_code=status.HTTP_200_OK,
    summary="Idempotently record goods receipt quantities and restock accepted items",
)
async def receive_purchase_order(
    request: Request,
    po_id: UUID,
    payload: GoodsReceiptCreateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> GoodsReceiptResultResponse:
    ip_address, request_id = _request_meta(request)
    return await service.receive_purchase_order(
        po_id,
        payload,
        idempotency_key=idempotency_key,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )


@purchase_orders_admin_router.post(
    "/{po_id}/close-short",
    response_model=PurchaseOrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Close remaining outstanding quantities short on a partial PO (STORE_MANAGER+)",
)
async def close_short_purchase_order(
    request: Request,
    po_id: UUID,
    payload: PurchaseOrderCloseShortRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[PurchasingService, Depends(get_purchasing_service)],
) -> PurchaseOrderDetailResponse:
    ip_address, request_id = _request_meta(request)
    return await service.close_short_purchase_order(
        po_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=UserRole(current_user.role),
        ip_address=ip_address,
        request_id=request_id,
    )
