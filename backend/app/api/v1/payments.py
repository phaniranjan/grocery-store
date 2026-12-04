from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, status

from app.modules.auth.dependencies import require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.payments.dependencies import get_admin_refund_service
from app.modules.payments.refund_service import AdminRefundService
from app.modules.payments.schemas import AdminManualRefundRequest, AdminManualRefundResponse

admin_router = APIRouter(prefix="/api/v1/admin/orders", tags=["admin-payments"])


@admin_router.post(
    "/{order_id}/refunds",
    response_model=AdminManualRefundResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Issue full or partial Stripe refund for an order (STORE_MANAGER+)",
)
async def issue_admin_manual_refund(
    order_id: UUID,
    payload: AdminManualRefundRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[AdminRefundService, Depends(get_admin_refund_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> AdminManualRefundResponse:
    ip_address = request.client.host if request.client is not None else None
    request_id = getattr(request.state, "request_id", None) or request.headers.get("X-Request-ID")
    return await service.issue_manual_refund(
        order_id=order_id,
        payload=payload,
        idempotency_key=idempotency_key,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        request_id=request_id,
    )
