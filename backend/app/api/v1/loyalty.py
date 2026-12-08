from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, status

from app.api.v1.catalogue import _extract_request_context
from app.modules.auth.dependencies import get_current_user, require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.loyalty.dependencies import get_loyalty_service
from app.modules.loyalty.models import LoyaltyTransactionType
from app.modules.loyalty.schemas import (
    AdminLoyaltyAdjustmentRequest,
    AdminLoyaltyCustomerDetailResponse,
    AdminLoyaltyCustomerListResponse,
    LoyaltyAccountSummaryResponse,
    LoyaltyConfigResponse,
    LoyaltyConfigUpdateRequest,
    LoyaltyTransactionListResponse,
    LoyaltyTransactionResponse,
)
from app.modules.loyalty.service import LoyaltyService

router = APIRouter(prefix="/api/v1/loyalty", tags=["loyalty"])
admin_router = APIRouter(prefix="/api/v1/admin/loyalty", tags=["admin-loyalty"])


@router.get(
    "/account",
    response_model=LoyaltyAccountSummaryResponse,
    status_code=status.HTTP_200_OK,
    summary="Get authenticated customer's loyalty balance, redeemable value, and active rules",
)
async def get_loyalty_account(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    loyalty_service: Annotated[LoyaltyService, Depends(get_loyalty_service)],
) -> LoyaltyAccountSummaryResponse:
    return await loyalty_service.get_customer_account(current_user.id)


@router.get(
    "/transactions",
    response_model=LoyaltyTransactionListResponse,
    status_code=status.HTTP_200_OK,
    summary="List authenticated customer's immutable loyalty ledger transactions",
)
async def list_loyalty_transactions(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    loyalty_service: Annotated[LoyaltyService, Depends(get_loyalty_service)],
    transaction_type: Annotated[LoyaltyTransactionType | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LoyaltyTransactionListResponse:
    return await loyalty_service.list_customer_transactions(
        current_user.id,
        transaction_type=transaction_type,
        limit=limit,
        offset=offset,
    )


@admin_router.get(
    "/config",
    response_model=LoyaltyConfigResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect store-wide configurable loyalty earn and redeem settings",
)
async def get_admin_loyalty_config(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    loyalty_service: Annotated[LoyaltyService, Depends(get_loyalty_service)],
) -> LoyaltyConfigResponse:
    return await loyalty_service.get_admin_config()


@admin_router.patch(
    "/config",
    response_model=LoyaltyConfigResponse,
    status_code=status.HTTP_200_OK,
    summary="Update store-wide loyalty earn and redemption rules",
)
async def update_admin_loyalty_config(
    payload: LoyaltyConfigUpdateRequest,
    request: Request,
    actor: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    loyalty_service: Annotated[LoyaltyService, Depends(get_loyalty_service)],
) -> LoyaltyConfigResponse:
    ip_address, request_id = _extract_request_context(request)
    return await loyalty_service.update_admin_config(
        payload,
        actor_user_id=actor.id,
        actor_role=actor.role.value,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.get(
    "/customers",
    response_model=AdminLoyaltyCustomerListResponse,
    status_code=status.HTTP_200_OK,
    summary="Search and list customer loyalty wallets and point balances",
)
async def list_admin_loyalty_customers(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    loyalty_service: Annotated[LoyaltyService, Depends(get_loyalty_service)],
    q: Annotated[str | None, Query(max_length=120)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminLoyaltyCustomerListResponse:
    return await loyalty_service.list_admin_customers(query=q, limit=limit, offset=offset)


@admin_router.get(
    "/customers/{customer_id}",
    response_model=AdminLoyaltyCustomerDetailResponse,
    status_code=status.HTTP_200_OK,
    summary="Inspect a customer's loyalty balance and ledger history",
)
async def get_admin_loyalty_customer_detail(
    customer_id: UUID,
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    loyalty_service: Annotated[LoyaltyService, Depends(get_loyalty_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminLoyaltyCustomerDetailResponse:
    return await loyalty_service.get_admin_customer_detail(
        customer_id,
        limit=limit,
        offset=offset,
    )


@admin_router.post(
    "/customers/{customer_id}/adjustments",
    response_model=LoyaltyTransactionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Apply an audited manual credit or debit to a customer's loyalty wallet",
)
async def create_admin_loyalty_adjustment(
    customer_id: UUID,
    payload: AdminLoyaltyAdjustmentRequest,
    request: Request,
    actor: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    loyalty_service: Annotated[LoyaltyService, Depends(get_loyalty_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> LoyaltyTransactionResponse:
    ip_address, request_id = _extract_request_context(request)
    return await loyalty_service.create_admin_adjustment(
        customer_id,
        payload,
        idempotency_key=idempotency_key,
        actor_user_id=actor.id,
        actor_role=actor.role.value,
        ip_address=ip_address,
        request_id=request_id,
    )
