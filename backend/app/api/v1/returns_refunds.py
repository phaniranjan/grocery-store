from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status

from app.modules.auth.dependencies import get_current_user, require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.payments.models import RefundStatus
from app.modules.returns_refunds.dependencies import get_returns_refunds_service
from app.modules.returns_refunds.models import RefundRequestStatus, ReturnStatus
from app.modules.returns_refunds.schemas import (
    AdminRefundLedgerListResponse,
    AdminReturnCreateRequest,
    RefundRequestApproveRequest,
    RefundRequestCreateRequest,
    RefundRequestDecisionRequest,
    RefundRequestListResponse,
    RefundRequestResponse,
    RefundRequestReviewRequest,
    ReturnCreateRequest,
    ReturnDecisionRequest,
    ReturnInspectRequest,
    ReturnListResponse,
    ReturnReceiveRequest,
    ReturnResponse,
)
from app.modules.returns_refunds.service import ReturnsRefundsService

customer_router = APIRouter(prefix="/api/v1", tags=["returns-refunds"])
admin_router = APIRouter(prefix="/api/v1/admin", tags=["admin-returns-refunds"])


def _request_meta(request: Request) -> tuple[str | None, str | None]:
    ip_address = request.client.host if request.client is not None else None
    request_id = getattr(request.state, "request_id", None) or request.headers.get("X-Request-ID")
    return ip_address, request_id


@customer_router.post(
    "/orders/{order_id}/refund-requests",
    response_model=RefundRequestResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a customer refund request for a delivered or collected order",
)
async def create_customer_refund_request(
    order_id: UUID,
    payload: RefundRequestCreateRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> RefundRequestResponse:
    ip_address, request_id = _request_meta(request)
    return await service.create_customer_refund_request(
        user_id=current_user.id,
        order_id=order_id,
        payload=payload,
        ip_address=ip_address,
        request_id=request_id,
    )


@customer_router.get(
    "/orders/{order_id}/refund-requests",
    response_model=RefundRequestListResponse,
    status_code=status.HTTP_200_OK,
    summary="List customer refund requests for one of the customer's orders",
)
async def list_customer_order_refund_requests(
    order_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> RefundRequestListResponse:
    return await service.list_customer_order_refund_requests(
        user_id=current_user.id,
        order_id=order_id,
    )


@customer_router.post(
    "/refund-requests/{request_id}/cancel",
    response_model=RefundRequestResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel customer's REQUESTED refund request",
)
async def cancel_customer_refund_request(
    request_id: UUID,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    payload: RefundRequestDecisionRequest | None = None,
) -> RefundRequestResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.cancel_customer_refund_request(
        user_id=current_user.id,
        request_id=request_id,
        payload=payload or RefundRequestDecisionRequest(),
        ip_address=ip_address,
        request_id_hdr=req_trace_id,
    )


@customer_router.post(
    "/orders/{order_id}/returns",
    response_model=ReturnResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Request a physical return for items from a delivered or collected order",
)
async def create_customer_return(
    order_id: UUID,
    payload: ReturnCreateRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> ReturnResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.create_customer_return(
        user_id=current_user.id,
        order_id=order_id,
        payload=payload,
        ip_address=ip_address,
        request_id=req_trace_id,
    )


@customer_router.get(
    "/orders/{order_id}/returns",
    response_model=ReturnListResponse,
    status_code=status.HTTP_200_OK,
    summary="List customer physical return requests for an order",
)
async def list_customer_order_returns(
    order_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> ReturnListResponse:
    return await service.list_customer_order_returns(
        user_id=current_user.id,
        order_id=order_id,
    )


@customer_router.post(
    "/returns/{return_id}/cancel",
    response_model=ReturnResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel a customer physical return before receipt",
)
async def cancel_customer_return(
    return_id: UUID,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    payload: ReturnDecisionRequest | None = None,
) -> ReturnResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.cancel_customer_return(
        user_id=current_user.id,
        return_id=return_id,
        payload=payload or ReturnDecisionRequest(),
        ip_address=ip_address,
        request_id=req_trace_id,
    )


@admin_router.get(
    "/refunds",
    response_model=AdminRefundLedgerListResponse,
    status_code=status.HTTP_200_OK,
    summary="List Stripe refund ledger records across orders (STORE_MANAGER+)",
)
async def list_admin_refunds(
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    order_id: Annotated[UUID | None, Query()] = None,
    refund_status: Annotated[RefundStatus | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminRefundLedgerListResponse:
    _ = current_user
    return await service.list_admin_refunds(
        order_id=order_id,
        status=refund_status,
        q=q,
        limit=limit,
        offset=offset,
    )


@admin_router.get(
    "/refund-requests",
    response_model=RefundRequestListResponse,
    status_code=status.HTTP_200_OK,
    summary="List and filter customer refund requests (STORE_MANAGER+)",
)
async def list_admin_refund_requests(
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    order_id: Annotated[UUID | None, Query()] = None,
    req_status: Annotated[RefundRequestStatus | None, Query(alias="status")] = None,
    requires_return: Annotated[bool | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RefundRequestListResponse:
    _ = current_user
    return await service.list_admin_refund_requests(
        order_id=order_id,
        status=req_status,
        requires_return=requires_return,
        q=q,
        limit=limit,
        offset=offset,
    )


@admin_router.get(
    "/refund-requests/{request_id}",
    response_model=RefundRequestResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect refund request detail with linked return and Stripe refund (STORE_MANAGER+)",
)
async def get_admin_refund_request_detail(
    request_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> RefundRequestResponse:
    _ = current_user
    return await service.get_admin_refund_request_detail(request_id)


@admin_router.post(
    "/refund-requests/{request_id}/review",
    response_model=RefundRequestResponse,
    status_code=status.HTTP_200_OK,
    summary="Move refund request UNDER_REVIEW and optionally require return (STORE_MANAGER+)",
)
async def review_admin_refund_request(
    request_id: UUID,
    payload: RefundRequestReviewRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> RefundRequestResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.review_refund_request(
        request_id=request_id,
        payload=payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        req_trace_id=req_trace_id,
    )


@admin_router.post(
    "/refund-requests/{request_id}/approve",
    response_model=RefundRequestResponse,
    status_code=status.HTTP_200_OK,
    summary=(
        "Idempotently approve refund request and execute recoverable Stripe refund (STORE_MANAGER+)"
    ),
)
async def approve_admin_refund_request(
    request_id: UUID,
    payload: RefundRequestApproveRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RefundRequestResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.approve_refund_request(
        request_id=request_id,
        payload=payload,
        idempotency_key=idempotency_key,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        req_trace_id=req_trace_id,
    )


@admin_router.post(
    "/refund-requests/{request_id}/retry-refund",
    response_model=RefundRequestResponse,
    status_code=status.HTTP_200_OK,
    summary="Retry or reconcile Stripe payout for an APPROVED refund request (STORE_MANAGER+)",
)
async def retry_admin_refund_request_payout(
    request_id: UUID,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> RefundRequestResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.retry_refund_request_payout(
        request_id=request_id,
        idempotency_key=idempotency_key,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        req_trace_id=req_trace_id,
    )


@admin_router.post(
    "/refund-requests/{request_id}/reject",
    response_model=RefundRequestResponse,
    status_code=status.HTTP_200_OK,
    summary="Reject a refund request without issuing a Stripe refund (STORE_MANAGER+)",
)
async def reject_admin_refund_request(
    request_id: UUID,
    payload: RefundRequestDecisionRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> RefundRequestResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.reject_refund_request(
        request_id=request_id,
        payload=payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        req_trace_id=req_trace_id,
    )


@admin_router.get(
    "/returns",
    response_model=ReturnListResponse,
    status_code=status.HTTP_200_OK,
    summary="List and filter physical return requests (STORE_MANAGER+)",
)
async def list_admin_returns(
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    order_id: Annotated[UUID | None, Query()] = None,
    ret_status: Annotated[ReturnStatus | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ReturnListResponse:
    _ = current_user
    return await service.list_admin_returns(
        order_id=order_id,
        status=ret_status,
        q=q,
        limit=limit,
        offset=offset,
    )


@admin_router.get(
    "/returns/{return_id}",
    response_model=ReturnResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect physical return detail and item inspection dispositions (STORE_MANAGER+)",
)
async def get_admin_return_detail(
    return_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> ReturnResponse:
    _ = current_user
    return await service.get_admin_return_detail(return_id)


@admin_router.post(
    "/orders/{order_id}/returns",
    response_model=ReturnResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Log a store/driver physical return on an order (STORE_MANAGER+)",
)
async def create_admin_return(
    order_id: UUID,
    payload: AdminReturnCreateRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
) -> ReturnResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.create_admin_return(
        order_id=order_id,
        payload=payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        request_id=req_trace_id,
    )


@admin_router.post(
    "/returns/{return_id}/authorize",
    response_model=ReturnResponse,
    status_code=status.HTTP_200_OK,
    summary="Authorize a customer physical return request (STORE_MANAGER+)",
)
async def authorize_admin_return(
    return_id: UUID,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    payload: ReturnDecisionRequest | None = None,
) -> ReturnResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.authorize_return(
        return_id=return_id,
        payload=payload or ReturnDecisionRequest(),
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        request_id=req_trace_id,
    )


@admin_router.post(
    "/returns/{return_id}/reject",
    response_model=ReturnResponse,
    status_code=status.HTTP_200_OK,
    summary="Reject a physical return request without affecting inventory (STORE_MANAGER+)",
)
async def reject_admin_return(
    return_id: UUID,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    payload: ReturnDecisionRequest | None = None,
) -> ReturnResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.reject_return(
        return_id=return_id,
        payload=payload or ReturnDecisionRequest(),
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        request_id=req_trace_id,
    )


@admin_router.post(
    "/returns/{return_id}/receive",
    response_model=ReturnResponse,
    status_code=status.HTTP_200_OK,
    summary=(
        "Idempotently record physical receipt of returned goods prior to inspection "
        "(STORE_MANAGER+)"
    ),
)
async def receive_admin_return(
    return_id: UUID,
    payload: ReturnReceiveRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ReturnResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.receive_return(
        return_id=return_id,
        payload=payload,
        idempotency_key=idempotency_key,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        request_id=req_trace_id,
    )


@admin_router.post(
    "/returns/{return_id}/inspect",
    response_model=ReturnResponse,
    status_code=status.HTTP_200_OK,
    summary=(
        "Idempotently inspect returned items and append RETURN_RESTOCK movements (STORE_MANAGER+)"
    ),
)
async def inspect_admin_return(
    return_id: UUID,
    payload: ReturnInspectRequest,
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    service: Annotated[ReturnsRefundsService, Depends(get_returns_refunds_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ReturnResponse:
    ip_address, req_trace_id = _request_meta(request)
    return await service.inspect_return(
        return_id=return_id,
        payload=payload,
        idempotency_key=idempotency_key,
        actor_user_id=current_user.id,
        actor_role=current_user.role.value,
        ip_address=ip_address,
        request_id=req_trace_id,
    )
