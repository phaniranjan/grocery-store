from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status

from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.customers.dependencies import get_customer_service
from app.modules.customers.schemas import (
    CreateCustomerAddressRequest,
    CustomerAddressResponse,
    CustomerProfileResponse,
    UpdateCustomerAddressRequest,
    UpdateCustomerProfileRequest,
)
from app.modules.customers.service import CustomerService

router = APIRouter(prefix="/api/v1/customers", tags=["customers"])


@router.get(
    "/me",
    response_model=CustomerProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Get authenticated customer profile",
)
async def get_my_profile(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    customer_service: Annotated[CustomerService, Depends(get_customer_service)],
) -> CustomerProfileResponse:
    return await customer_service.get_my_profile(current_user.id)


@router.patch(
    "/me",
    response_model=CustomerProfileResponse,
    status_code=status.HTTP_200_OK,
    summary="Update authenticated customer profile",
)
async def update_my_profile(
    request: Request,
    payload: UpdateCustomerProfileRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    customer_service: Annotated[CustomerService, Depends(get_customer_service)],
) -> CustomerProfileResponse:
    ip_address = request.client.host if request.client is not None else None
    request_id = getattr(request.state, "request_id", None) or request.headers.get("X-Request-ID")
    return await customer_service.update_my_profile(
        current_user.id,
        payload,
        ip_address=ip_address,
        request_id=request_id,
    )


@router.delete(
    "/me",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="GDPR delete and anonymize authenticated customer account",
)
async def delete_my_account(
    request: Request,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    customer_service: Annotated[CustomerService, Depends(get_customer_service)],
) -> None:
    ip_address = request.client.host if request.client is not None else None
    request_id = getattr(request.state, "request_id", None) or request.headers.get("X-Request-ID")
    await customer_service.delete_my_account(
        user_id=current_user.id,
        ip_address=ip_address,
        request_id=request_id,
    )


@router.get(
    "/me/addresses",
    response_model=list[CustomerAddressResponse],
    status_code=status.HTTP_200_OK,
    summary="List saved delivery addresses",
)
async def list_my_addresses(
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    customer_service: Annotated[CustomerService, Depends(get_customer_service)],
) -> list[CustomerAddressResponse]:
    return await customer_service.list_addresses(current_user.id)


@router.post(
    "/me/addresses",
    response_model=CustomerAddressResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new saved delivery address",
)
async def create_my_address(
    payload: CreateCustomerAddressRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    customer_service: Annotated[CustomerService, Depends(get_customer_service)],
) -> CustomerAddressResponse:
    return await customer_service.create_address(current_user.id, payload)


@router.patch(
    "/me/addresses/{address_id}",
    response_model=CustomerAddressResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a saved delivery address",
)
async def update_my_address(
    address_id: UUID,
    payload: UpdateCustomerAddressRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    customer_service: Annotated[CustomerService, Depends(get_customer_service)],
) -> CustomerAddressResponse:
    return await customer_service.update_address(current_user.id, address_id, payload)


@router.delete(
    "/me/addresses/{address_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a saved delivery address",
)
async def delete_my_address(
    address_id: UUID,
    current_user: Annotated[AuthenticatedUserResponse, Depends(get_current_user)],
    customer_service: Annotated[CustomerService, Depends(get_customer_service)],
) -> None:
    await customer_service.delete_address(current_user.id, address_id)
