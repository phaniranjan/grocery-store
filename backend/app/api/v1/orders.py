from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status

from app.api.v1.catalogue import _extract_request_context
from app.modules.auth.dependencies import get_current_user, require_picker_staff
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.orders.dependencies import get_orders_service
from app.modules.orders.models import OrderStatus
from app.modules.orders.schemas import (
    AdminOrderStatusTransitionRequest,
    CustomerOrderCancelRequest,
    LocalPaymentSimulationRequest,
    OrderDetailResponse,
    OrderItemPickRequest,
    OrderItemSubstituteRequest,
    OrderListResponse,
    OrderPaymentSessionResponse,
)
from app.modules.orders.service import OrdersService
from app.modules.payments.dependencies import get_payment_lifecycle_service
from app.modules.payments.service import PaymentLifecycleService
from app.modules.slots.models import FulfilmentType

router = APIRouter(prefix="/api/v1/orders", tags=["orders"])
admin_router = APIRouter(prefix="/api/v1/admin/orders", tags=["admin-orders"])


@router.get(
    "",
    response_model=OrderListResponse,
    status_code=status.HTTP_200_OK,
    summary="List authenticated customer's orders",
)
async def list_customer_orders(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OrderListResponse:
    return await orders_service.list_customer_orders(
        current_user.id,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{order_id}",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get full order detail for authenticated customer",
)
async def get_customer_order_detail(
    order_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
) -> OrderDetailResponse:
    return await orders_service.get_customer_order_detail(current_user.id, order_id)


@router.get(
    "/{order_id}/payment-session",
    response_model=OrderPaymentSessionResponse,
    status_code=status.HTTP_200_OK,
    summary=(
        "Retrieve retryable Stripe PaymentIntent client_secret for an authenticated customer's "
        "active PENDING_PAYMENT order"
    ),
)
async def get_customer_order_payment_session(
    order_id: UUID,
    response: Response,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    payment_service: Annotated[PaymentLifecycleService, Depends(get_payment_lifecycle_service)],
) -> OrderPaymentSessionResponse:
    response.headers["Cache-Control"] = "no-store"
    return await payment_service.get_customer_order_payment_session(
        user_id=current_user.id,
        order_id=order_id,
    )


@router.post(
    "/{order_id}/sync-payment",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary=(
        "Retrieve authoritative Stripe PaymentIntent status for a customer's order and "
        "converge confirmation or hold release idempotently"
    ),
)
async def sync_customer_order_payment(
    order_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
    payment_service: Annotated[PaymentLifecycleService, Depends(get_payment_lifecycle_service)],
) -> OrderDetailResponse:
    await payment_service.sync_customer_order_payment(
        user_id=current_user.id,
        order_id=order_id,
    )
    return await orders_service.get_customer_order_detail(current_user.id, order_id)


@router.post(
    "/{order_id}/simulate-payment",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary=(
        "Explicitly complete a local simulated payment (APP_ENV=local and "
        "ENABLE_LOCAL_PAYMENT_SIMULATION=true only)"
    ),
)
async def simulate_local_customer_order_payment(
    request: Request,
    order_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
    payment_service: Annotated[PaymentLifecycleService, Depends(get_payment_lifecycle_service)],
    payload: Annotated[LocalPaymentSimulationRequest | None, Body()] = None,
) -> OrderDetailResponse:
    settings = request.app.state.settings
    body = payload or LocalPaymentSimulationRequest()
    await payment_service.simulate_local_order_payment(
        user_id=current_user.id,
        order_id=order_id,
        outcome=body.outcome,
        app_env=settings.app_env,
        simulation_enabled=settings.enable_local_payment_simulation,
    )
    return await orders_service.get_customer_order_detail(current_user.id, order_id)


@router.post(
    "/{order_id}/cancel",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Self-cancel a CONFIRMED customer order before slot cutoff and initiate full refund",
)
async def cancel_customer_order(
    request: Request,
    order_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
    payload: Annotated[CustomerOrderCancelRequest | None, Body()] = None,
) -> OrderDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await orders_service.cancel_customer_order(
        current_user.id,
        order_id,
        payload or CustomerOrderCancelRequest(),
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.get(
    "",
    response_model=OrderListResponse,
    status_code=status.HTTP_200_OK,
    summary="List orders for picking and store administration",
)
async def list_admin_orders(
    _: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
    status_filter: Annotated[OrderStatus | None, Query(alias="status")] = None,
    slot_id: Annotated[UUID | None, Query()] = None,
    fulfilment_type: Annotated[FulfilmentType | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> OrderListResponse:
    return await orders_service.list_admin_orders(
        status=status_filter,
        slot_id=slot_id,
        fulfilment_type=fulfilment_type,
        q=q,
        limit=limit,
        offset=offset,
    )


@admin_router.get(
    "/{order_id}",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Get full operational order detail for picking and store staff",
)
async def get_admin_order_detail(
    order_id: UUID,
    _: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
) -> OrderDetailResponse:
    return await orders_service.get_admin_order_detail(order_id)


@admin_router.patch(
    "/{order_id}/status",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Transition order status through picking, packing, or store cancellation",
)
async def transition_admin_order_status(
    request: Request,
    order_id: UUID,
    payload: AdminOrderStatusTransitionRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
) -> OrderDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await orders_service.transition_order_status(
        order_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "/{order_id}/items/{item_id}/pick",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Mark an order item as PICKED or OUT_OF_STOCK during PICKING",
)
async def pick_admin_order_item(
    request: Request,
    order_id: UUID,
    item_id: UUID,
    payload: OrderItemPickRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
) -> OrderDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await orders_service.pick_order_item(
        order_id,
        item_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "/{order_id}/items/{item_id}/substitute",
    response_model=OrderDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Substitute an unavailable ALLOW_SIMILAR order item during PICKING",
)
async def substitute_admin_order_item(
    request: Request,
    order_id: UUID,
    item_id: UUID,
    payload: OrderItemSubstituteRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    orders_service: Annotated[OrdersService, Depends(get_orders_service)],
) -> OrderDetailResponse:
    ip_address, request_id = _extract_request_context(request)
    return await orders_service.substitute_order_item(
        order_id,
        item_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )
