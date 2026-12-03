from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.v1.catalogue import _extract_request_context
from app.core.exceptions import ValidationDomainError
from app.modules.auth.dependencies import require_store_manager
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.slots.dependencies import get_slot_service
from app.modules.slots.models import FulfilmentType
from app.modules.slots.schemas import (
    AdminSlotListResponse,
    FulfilmentQuoteResponse,
    PublicSlotListResponse,
    SlotCreateRequest,
    SlotGenerateRequest,
    SlotGenerateResponse,
    SlotResponse,
    SlotUpdateRequest,
    parse_non_negative_eur_query,
)
from app.modules.slots.service import SlotService

router = APIRouter(prefix="/api/v1/slots", tags=["slots"])
admin_router = APIRouter(prefix="/api/v1/admin/slots", tags=["admin-slots"])


def _parse_subtotal_query(raw: str) -> Decimal:
    try:
        return parse_non_negative_eur_query(raw, field_name="merchandise_subtotal_incl_vat")
    except ValueError as exc:
        raise ValidationDomainError(str(exc), code="INVALID_SUBTOTAL") from exc


@router.get(
    "",
    response_model=PublicSlotListResponse,
    status_code=status.HTTP_200_OK,
    summary="List open delivery or collection slots within a date range",
)
async def list_public_slots(
    slot_service: Annotated[SlotService, Depends(get_slot_service)],
    slot_type: Annotated[FulfilmentType | None, Query(alias="type")] = None,
    from_date: Annotated[date | None, Query(alias="from")] = None,
    to_date: Annotated[date | None, Query(alias="to")] = None,
    eircode: Annotated[str | None, Query(max_length=16)] = None,
    merchandise_subtotal_incl_vat: Annotated[
        str,
        Query(description="Optional EUR merchandise subtotal string for delivery fee quote."),
    ] = "0.00",
) -> PublicSlotListResponse:
    subtotal = _parse_subtotal_query(merchandise_subtotal_incl_vat)
    return await slot_service.list_open_slots(
        slot_type=slot_type,
        from_date=from_date,
        to_date=to_date,
        eircode=eircode,
        merchandise_subtotal_incl_vat=subtotal,
    )


@router.get(
    "/serviceability",
    response_model=FulfilmentQuoteResponse,
    status_code=status.HTTP_200_OK,
    summary="Validate Eircode delivery serviceability and quote delivery or collection fees",
)
async def check_slot_serviceability(
    slot_service: Annotated[SlotService, Depends(get_slot_service)],
    slot_type: Annotated[FulfilmentType, Query(alias="type")] = FulfilmentType.DELIVERY,
    eircode: Annotated[str | None, Query(max_length=16)] = None,
    merchandise_subtotal_incl_vat: Annotated[str, Query()] = "0.00",
) -> FulfilmentQuoteResponse:
    subtotal = _parse_subtotal_query(merchandise_subtotal_incl_vat)
    return await slot_service.check_serviceability(
        slot_type=slot_type,
        eircode=eircode,
        merchandise_subtotal_incl_vat=subtotal,
    )


@admin_router.get(
    "",
    response_model=AdminSlotListResponse,
    status_code=status.HTTP_200_OK,
    summary="List all fulfilment slots (including full, blocked, and past-cutoff) for admins",
)
async def list_admin_slots(
    _: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    slot_service: Annotated[SlotService, Depends(get_slot_service)],
    slot_type: Annotated[FulfilmentType | None, Query(alias="type")] = None,
    from_date: Annotated[date | None, Query(alias="from")] = None,
    to_date: Annotated[date | None, Query(alias="to")] = None,
) -> AdminSlotListResponse:
    return await slot_service.list_admin_slots(
        slot_type=slot_type,
        from_date=from_date,
        to_date=to_date,
    )


@admin_router.post(
    "/generate",
    response_model=SlotGenerateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate recurring delivery and collection slots over N days from templates",
)
async def generate_slots(
    request: Request,
    payload: SlotGenerateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    slot_service: Annotated[SlotService, Depends(get_slot_service)],
) -> SlotGenerateResponse:
    ip_address, request_id = _extract_request_context(request)
    return await slot_service.generate_slots(
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.post(
    "",
    response_model=SlotResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an ad-hoc delivery or collection slot",
)
async def create_slot(
    request: Request,
    payload: SlotCreateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    slot_service: Annotated[SlotService, Depends(get_slot_service)],
) -> SlotResponse:
    ip_address, request_id = _extract_request_context(request)
    return await slot_service.create_slot(
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )


@admin_router.patch(
    "/{slot_id}",
    response_model=SlotResponse,
    status_code=status.HTTP_200_OK,
    summary="Update slot max_orders capacity, cutoff_at, or block status",
)
async def update_slot(
    request: Request,
    slot_id: UUID,
    payload: SlotUpdateRequest,
    current_user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    slot_service: Annotated[SlotService, Depends(get_slot_service)],
) -> SlotResponse:
    ip_address, request_id = _extract_request_context(request)
    return await slot_service.update_slot(
        slot_id,
        payload,
        actor_user_id=current_user.id,
        actor_role=current_user.role,
        ip_address=ip_address,
        request_id=request_id,
    )
