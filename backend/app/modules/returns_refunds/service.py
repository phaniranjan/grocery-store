import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    InvalidOrderStateTransitionError,
    NotFoundError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.core.money import ZERO_EUR, quantize_eur, to_stripe_cents
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.catalogue.models import PricingUnit
from app.modules.checkout.gateway import StripeOperationsGateway
from app.modules.checkout.models import IdempotencyKeyModel, IdempotencyStatus
from app.modules.inventory.models import InventoryMovementModel, InventoryMovementReason
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import OrderItemModel, OrderModel, OrderStatusHistoryModel
from app.modules.payments.models import PaymentStatus, RefundModel, RefundStatus
from app.modules.payments.transitions import (
    classify_stripe_refund_result,
    compute_committed_refunds,
    recompute_payment_refund_totals,
)
from app.modules.returns_refunds.models import (
    RefundReasonCode,
    RefundRequestItemModel,
    RefundRequestModel,
    RefundRequestStatus,
    ReturnItemModel,
    ReturnMethod,
    ReturnRequestModel,
    ReturnStatus,
)
from app.modules.returns_refunds.repository import (
    ReturnsRefundsRepository,
    SqlAlchemyReturnsRefundsRepository,
)
from app.modules.returns_refunds.schemas import (
    AdminRefundLedgerItemResponse,
    AdminRefundLedgerListResponse,
    AdminReturnCreateRequest,
    LinkedReturnSummary,
    LinkedStripeRefundSummary,
    RefundRequestApproveRequest,
    RefundRequestCreateRequest,
    RefundRequestDecisionRequest,
    RefundRequestItemResponse,
    RefundRequestListResponse,
    RefundRequestResponse,
    RefundRequestReviewRequest,
    ReturnCreateRequest,
    ReturnDecisionRequest,
    ReturnInspectRequest,
    ReturnItemResponse,
    ReturnListResponse,
    ReturnReceiveRequest,
    ReturnResponse,
)
from app.modules.returns_refunds.state_machine import (
    allocate_approved_amounts_to_items,
    compute_item_consumed_refunds_eur,
    compute_item_fulfilled_qty,
    compute_item_refundable_cap_eur,
    compute_return_item_consumed_qty,
    resolve_physical_delivered_product_id,
    validate_inspection_breakdown,
    validate_order_eligible_for_post_fulfilment,
    validate_refund_request_transition,
    validate_return_transition,
    validate_unit_or_kg_qty,
)

_IDEMPOTENCY_TTL = timedelta(hours=24)
_REFUND_LEASE_TTL = timedelta(seconds=120)
_QTY_SCALE = Decimal("0.001")
_ZERO_QTY = Decimal("0.000")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _generate_doc_number(prefix: str, now: datetime) -> str:
    return f"{prefix}-{now.strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"


def _normalize_idempotency_key(raw_key: str | None) -> str:
    if raw_key is None or not raw_key.strip():
        raise ValidationDomainError(
            "Idempotency-Key header is required.",
            code="MISSING_IDEMPOTENCY_KEY",
        )
    cleaned = raw_key.strip()
    if len(cleaned) > 128:
        raise ValidationDomainError(
            "Idempotency-Key header cannot exceed 128 characters.",
            code="INVALID_IDEMPOTENCY_KEY",
        )
    return cleaned


def _hash_payload(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class _PendingApprovedRefundTask:
    refund_request_id: UUID
    request_number: str
    refund_id: UUID
    order_id: UUID
    order_number: str
    customer_id: UUID
    payment_id: UUID
    payment_intent_id: str
    amount_eur: Decimal
    reason: str
    lease_token: str


class ReturnsRefundsService:
    """Domain orchestrator for customer refund requests, physical returns, and restocking."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        payment_gateway: StripeOperationsGateway,
        repo_factory: Callable[
            [AsyncSession], ReturnsRefundsRepository
        ] = SqlAlchemyReturnsRefundsRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._payment_gateway = payment_gateway
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def _hydrate_refund_request(
        self, repo: ReturnsRefundsRepository, req: RefundRequestModel
    ) -> RefundRequestResponse:
        order = await repo.get_order_by_id(req.order_id)
        items = await repo.list_refund_request_items(req.id)
        linked_returns = await repo.list_returns_for_refund_request(req.id)
        refund_summary: LinkedStripeRefundSummary | None = None
        if req.refund_id is not None:
            refunds = await repo.list_refunds_for_order(req.order_id)
            matched = next((r for r in refunds if r.id == req.refund_id), None)
            if matched is not None:
                refund_summary = LinkedStripeRefundSummary(
                    id=matched.id,
                    stripe_refund_id=matched.stripe_refund_id,
                    amount=quantize_eur(matched.amount),
                    reason=matched.reason,
                    status=RefundStatus(matched.status),
                    created_at=matched.created_at,
                )

        return RefundRequestResponse(
            id=req.id,
            request_number=req.request_number,
            order_id=req.order_id,
            order_number=order.order_number if order is not None else None,
            customer_id=req.customer_id,
            requested_by_user_id=req.requested_by_user_id,
            status=RefundRequestStatus(req.status),
            reason_code=RefundReasonCode(req.reason_code),
            reason=req.reason,
            requires_return=req.requires_return,
            requested_amount=quantize_eur(req.requested_amount),
            approved_amount=(
                quantize_eur(req.approved_amount) if req.approved_amount is not None else None
            ),
            refund_id=req.refund_id,
            approval_idempotency_key=req.approval_idempotency_key,
            refund=refund_summary,
            linked_returns=[
                LinkedReturnSummary(
                    id=ret.id,
                    return_number=ret.return_number,
                    status=ReturnStatus(ret.status),
                    return_method=ReturnMethod(ret.return_method),
                    created_at=ret.created_at,
                )
                for ret in linked_returns
            ],
            reviewed_by_user_id=req.reviewed_by_user_id,
            reviewed_at=req.reviewed_at,
            approved_by_user_id=req.approved_by_user_id,
            approved_at=req.approved_at,
            rejected_by_user_id=req.rejected_by_user_id,
            rejected_at=req.rejected_at,
            cancelled_by_user_id=req.cancelled_by_user_id,
            cancelled_at=req.cancelled_at,
            resolution_note=req.resolution_note,
            version=req.version,
            created_at=req.created_at,
            updated_at=req.updated_at,
            items=[
                RefundRequestItemResponse(
                    id=item.id,
                    order_item_id=item.order_item_id,
                    product_id=item.product_id,
                    requested_qty=Decimal(item.requested_qty).quantize(_QTY_SCALE),
                    requested_amount=quantize_eur(item.requested_amount),
                    approved_amount=(
                        quantize_eur(item.approved_amount)
                        if item.approved_amount is not None
                        else None
                    ),
                    reason=item.reason,
                )
                for item in items
            ],
        )

    async def _hydrate_return(
        self, repo: ReturnsRefundsRepository, ret: ReturnRequestModel
    ) -> ReturnResponse:
        order = await repo.get_order_by_id(ret.order_id)
        items = await repo.list_return_items(ret.id)
        return ReturnResponse(
            id=ret.id,
            return_number=ret.return_number,
            order_id=ret.order_id,
            order_number=order.order_number if order is not None else None,
            customer_id=ret.customer_id,
            refund_request_id=ret.refund_request_id,
            requested_by_user_id=ret.requested_by_user_id,
            return_method=ReturnMethod(ret.return_method),
            status=ReturnStatus(ret.status),
            reason=ret.reason,
            authorized_by_user_id=ret.authorized_by_user_id,
            authorized_at=ret.authorized_at,
            received_by_user_id=ret.received_by_user_id,
            received_at=ret.received_at,
            inspected_by_user_id=ret.inspected_by_user_id,
            inspected_at=ret.inspected_at,
            rejected_by_user_id=ret.rejected_by_user_id,
            rejected_at=ret.rejected_at,
            cancelled_by_user_id=ret.cancelled_by_user_id,
            cancelled_at=ret.cancelled_at,
            notes=ret.notes,
            inspection_notes=ret.inspection_notes,
            version=ret.version,
            created_at=ret.created_at,
            updated_at=ret.updated_at,
            items=[
                ReturnItemResponse(
                    id=item.id,
                    order_item_id=item.order_item_id,
                    product_id=item.product_id,
                    sku_snapshot=item.sku_snapshot,
                    product_name_snapshot=item.product_name_snapshot,
                    pricing_unit_snapshot=PricingUnit(item.pricing_unit_snapshot),
                    requested_qty=Decimal(item.requested_qty).quantize(_QTY_SCALE),
                    received_qty=Decimal(item.received_qty).quantize(_QTY_SCALE),
                    restockable_qty=Decimal(item.restockable_qty).quantize(_QTY_SCALE),
                    damaged_qty=Decimal(item.damaged_qty).quantize(_QTY_SCALE),
                    disposed_qty=Decimal(item.disposed_qty).quantize(_QTY_SCALE),
                    inspection_note=item.inspection_note,
                )
                for item in items
            ],
        )

    async def create_customer_refund_request(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        payload: RefundRequestCreateRequest,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> RefundRequestResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")

            validate_order_eligible_for_post_fulfilment(order.status)

            payment = await repo.get_payment_by_order_id(order.id, for_update=True)
            if payment is None or payment.status not in (
                PaymentStatus.SUCCEEDED.value,
                PaymentStatus.PARTIALLY_REFUNDED.value,
            ):
                raise ConflictError(
                    "Order does not have a remaining captured payment eligible for refund.",
                    code="INVALID_PAYMENT_STATE",
                )

            refunds = await repo.list_refunds_for_order(order.id, for_update=True)
            remaining = quantize_eur(
                quantize_eur(payment.amount_captured) - compute_committed_refunds(refunds)
            )
            requested_amount = (
                quantize_eur(payload.requested_amount)
                if payload.requested_amount is not None
                else quantize_eur(sum((i.requested_amount for i in payload.items), ZERO_EUR))
            )
            if (
                remaining <= ZERO_EUR
                or requested_amount <= ZERO_EUR
                or requested_amount > remaining
            ):
                raise ValidationDomainError(
                    "Requested refund exceeds remaining captured payment amount.",
                    code="REFUND_EXCEEDS_CAPTURED_AMOUNT",
                    details=[{"remaining_refundable": f"{max(ZERO_EUR, remaining):.2f}"}],
                )

            order_items = await repo.list_order_items(order.id)
            items_by_id: dict[UUID, OrderItemModel] = {item.id: item for item in order_items}
            substitutions = await repo.list_substitutions_for_order(order.id)
            subs_by_item_id = {sub.order_item_id: sub for sub in substitutions}
            existing_req_items = await repo.list_refund_request_items_for_order(
                order.id, for_update=True
            )
            consumed_by_item = compute_item_consumed_refunds_eur(
                existing_req_items,
                include_pending_requests=True,
            )

            seen_item_ids: set[UUID] = set()
            request_items: list[RefundRequestItemModel] = []
            req_id = uuid4()
            for entry in payload.items:
                if entry.order_item_id in seen_item_ids:
                    raise ValidationDomainError(
                        f"Duplicate order item '{entry.order_item_id}' in refund request.",
                        code="DUPLICATE_ORDER_ITEM",
                    )
                seen_item_ids.add(entry.order_item_id)
                order_item = items_by_id.get(entry.order_item_id)
                if order_item is None:
                    raise NotFoundError(
                        f"Order item '{entry.order_item_id}' not found on order.",
                        code="ORDER_ITEM_NOT_FOUND",
                    )
                fulfilled = compute_item_fulfilled_qty(order_item)
                validate_unit_or_kg_qty(
                    entry.requested_qty,
                    PricingUnit(order_item.pricing_unit),
                    label=f"{order_item.sku_snapshot} requested_qty",
                )
                if entry.requested_qty > fulfilled:
                    raise ValidationDomainError(
                        f"Requested qty exceeds fulfilled qty ({fulfilled}) "
                        f"for '{order_item.sku_snapshot}'.",
                        code="EXCEEDS_FULFILLED_QTY",
                    )
                sub = subs_by_item_id.get(order_item.id)
                line_cap = compute_item_refundable_cap_eur(order_item, sub)
                already_claimed = consumed_by_item.get(order_item.id, ZERO_EUR)
                remaining_item_cap = max(ZERO_EUR, quantize_eur(line_cap - already_claimed))
                req_line_amount = quantize_eur(entry.requested_amount)
                if req_line_amount > remaining_item_cap:
                    raise ValidationDomainError(
                        f"Requested refund ({req_line_amount:.2f}) exceeds remaining refundable "
                        f"line balance ({remaining_item_cap:.2f}) for '{order_item.sku_snapshot}'.",
                        code="EXCEEDS_ITEM_REFUNDABLE_CAP",
                        details=[
                            {
                                "order_item_id": str(order_item.id),
                                "line_cap": f"{line_cap:.2f}",
                                "already_claimed_or_refunded": f"{already_claimed:.2f}",
                                "remaining_item_refundable": f"{remaining_item_cap:.2f}",
                            }
                        ],
                    )
                request_items.append(
                    RefundRequestItemModel(
                        id=uuid4(),
                        refund_request_id=req_id,
                        order_item_id=order_item.id,
                        product_id=resolve_physical_delivered_product_id(order_item, sub),
                        requested_qty=entry.requested_qty,
                        requested_amount=req_line_amount,
                        reason=entry.reason,
                    )
                )

            linked_ret: ReturnRequestModel | None = None
            if payload.return_id is not None:
                linked_ret = await repo.get_return_request_by_id(payload.return_id, for_update=True)
                if linked_ret is None or linked_ret.order_id != order.id:
                    raise NotFoundError(
                        "Return request not found on this order.", code="RETURN_NOT_FOUND"
                    )
                if linked_ret.status in (ReturnStatus.CANCELLED.value, ReturnStatus.REJECTED.value):
                    raise ConflictError(
                        "Cannot link a cancelled or rejected return to a refund request.",
                        code="INVALID_RETURN_STATE",
                    )
                if linked_ret.refund_request_id is not None:
                    raise ConflictError(
                        "Return request is already linked to another refund request.",
                        code="RETURN_ALREADY_LINKED",
                    )

            req = RefundRequestModel(
                id=req_id,
                request_number=_generate_doc_number("RFR", now),
                order_id=order.id,
                customer_id=order.customer_id,
                requested_by_user_id=user_id,
                status=RefundRequestStatus.REQUESTED.value,
                reason_code=payload.reason_code.value,
                reason=payload.reason,
                requires_return=payload.requires_return,
                requested_amount=requested_amount,
                version=1,
                created_at=now,
                updated_at=now,
            )
            await repo.add_refund_request(req)
            await repo.flush()
            if request_items:
                await repo.add_refund_request_items(request_items)
                await repo.flush()
            if linked_ret is not None:
                linked_ret.refund_request_id = req.id
                linked_ret.version += 1
                linked_ret.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=user_id,
                    actor_role="CUSTOMER",
                    action="REFUND_REQUEST_CREATED",
                    entity_type="refund_request",
                    entity_id=req.id,
                    before_state=None,
                    after_state={
                        "request_number": req.request_number,
                        "order_id": str(order.id),
                        "requested_amount": f"{requested_amount:.2f}",
                        "requires_return": req.requires_return,
                        "reason_code": req.reason_code,
                    },
                    ip_address=ip_address,
                    request_id=request_id,
                    created_at=now,
                )
            )
            result = await self._hydrate_refund_request(repo, req)
            await uow.commit()
            return result

    async def list_customer_order_refund_requests(
        self, *, user_id: UUID, order_id: UUID
    ) -> RefundRequestListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            rows, total = await repo.list_refund_requests(
                order_id=order.id, customer_id=profile.id, limit=100, offset=0
            )
            hydrated = [await self._hydrate_refund_request(repo, r) for r in rows]
            return RefundRequestListResponse(items=hydrated, total=total, limit=100, offset=0)

    async def cancel_customer_refund_request(
        self,
        *,
        user_id: UUID,
        request_id: UUID,
        payload: RefundRequestDecisionRequest,
        ip_address: str | None = None,
        request_id_hdr: str | None = None,
    ) -> RefundRequestResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError("Refund request not found.", code="REFUND_REQUEST_NOT_FOUND")
            order, req = await self._lock_order_then_refund_request(repo, request_id)
            if req.customer_id != profile.id:
                raise NotFoundError("Refund request not found.", code="REFUND_REQUEST_NOT_FOUND")
            if req.status != RefundRequestStatus.REQUESTED.value:
                raise InvalidOrderStateTransitionError(
                    f"Customers can only cancel REQUESTED refund requests (current: {req.status})."
                )
            validate_refund_request_transition(req.status, RefundRequestStatus.CANCELLED)

            prev = req.status
            req.status = RefundRequestStatus.CANCELLED.value
            req.cancelled_by_user_id = user_id
            req.cancelled_at = now
            if payload.resolution_note:
                req.resolution_note = payload.resolution_note
            req.version += 1
            req.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=user_id,
                    actor_role="CUSTOMER",
                    action="REFUND_REQUEST_CANCELLED",
                    entity_type="refund_request",
                    entity_id=req.id,
                    before_state={"status": prev},
                    after_state={"status": req.status, "resolution_note": req.resolution_note},
                    ip_address=ip_address,
                    request_id=request_id_hdr,
                    created_at=now,
                )
            )
            await repo.enqueue_outbox_job_idempotent(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=f"refund_request_cancelled:{req.id}",
                    payload={
                        "event": "REFUND_REQUEST_CANCELLED",
                        "order_id": str(order.id),
                        "order_number": order.order_number,
                        "customer_id": str(order.customer_id),
                        "request_number": req.request_number,
                    },
                    next_retry_at=now,
                    status="PENDING",
                    attempts=0,
                    max_attempts=5,
                    created_at=now,
                )
            )
            result = await self._hydrate_refund_request(repo, req)
            await uow.commit()
            return result

    async def list_admin_refunds(
        self,
        *,
        order_id: UUID | None = None,
        status: RefundStatus | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> AdminRefundLedgerListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_refunds_ledger(
                order_id=order_id,
                status=status.value if status is not None else None,
                q=q,
                limit=limit,
                offset=offset,
            )
            return AdminRefundLedgerListResponse(
                items=[
                    AdminRefundLedgerItemResponse(
                        id=r.id,
                        order_id=r.order_id,
                        order_number=order_number,
                        payment_id=r.payment_id,
                        payment_status=PaymentStatus(payment_status),
                        stripe_refund_id=r.stripe_refund_id,
                        amount=quantize_eur(r.amount),
                        reason=r.reason,
                        status=RefundStatus(r.status),
                        initiated_by_user_id=r.initiated_by_user_id,
                        created_at=r.created_at,
                    )
                    for r, order_number, payment_status in rows
                ],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def list_admin_refund_requests(
        self,
        *,
        order_id: UUID | None = None,
        status: RefundRequestStatus | None = None,
        requires_return: bool | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> RefundRequestListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_refund_requests(
                order_id=order_id,
                status=status.value if status is not None else None,
                requires_return=requires_return,
                q=q,
                limit=limit,
                offset=offset,
            )
            hydrated = [await self._hydrate_refund_request(repo, r) for r in rows]
            return RefundRequestListResponse(
                items=hydrated, total=total, limit=limit, offset=offset
            )

    async def get_admin_refund_request_detail(self, request_id: UUID) -> RefundRequestResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            req = await repo.get_refund_request_by_id(request_id)
            if req is None:
                raise NotFoundError("Refund request not found.", code="REFUND_REQUEST_NOT_FOUND")
            return await self._hydrate_refund_request(repo, req)

    async def review_refund_request(
        self,
        *,
        request_id: UUID,
        payload: RefundRequestReviewRequest,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        req_trace_id: str | None = None,
    ) -> RefundRequestResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order, req = await self._lock_order_then_refund_request(repo, request_id)
            validate_refund_request_transition(req.status, RefundRequestStatus.UNDER_REVIEW)

            prev = req.status
            req.status = RefundRequestStatus.UNDER_REVIEW.value
            if payload.requires_return is not None:
                req.requires_return = payload.requires_return
            if payload.resolution_note is not None:
                req.resolution_note = payload.resolution_note
            req.reviewed_by_user_id = actor_user_id
            req.reviewed_at = now
            req.version += 1
            req.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="REFUND_REQUEST_REVIEWED",
                    entity_type="refund_request",
                    entity_id=req.id,
                    before_state={"status": prev},
                    after_state={
                        "status": req.status,
                        "requires_return": req.requires_return,
                        "resolution_note": req.resolution_note,
                    },
                    ip_address=ip_address,
                    request_id=req_trace_id,
                    created_at=now,
                )
            )
            await repo.enqueue_outbox_job_idempotent(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=f"refund_request_under_review:{req.id}",
                    payload={
                        "event": "REFUND_REQUEST_UNDER_REVIEW",
                        "order_id": str(order.id),
                        "order_number": order.order_number,
                        "customer_id": str(order.customer_id),
                        "request_number": req.request_number,
                    },
                    next_retry_at=now,
                    status="PENDING",
                    attempts=0,
                    max_attempts=5,
                    created_at=now,
                )
            )
            result = await self._hydrate_refund_request(repo, req)
            await uow.commit()
            return result

    async def reject_refund_request(
        self,
        *,
        request_id: UUID,
        payload: RefundRequestDecisionRequest,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        req_trace_id: str | None = None,
    ) -> RefundRequestResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order, req = await self._lock_order_then_refund_request(repo, request_id)
            validate_refund_request_transition(req.status, RefundRequestStatus.REJECTED)

            prev = req.status
            req.status = RefundRequestStatus.REJECTED.value
            req.rejected_by_user_id = actor_user_id
            req.rejected_at = now
            req.resolution_note = payload.resolution_note or "Refund request declined."
            req.version += 1
            req.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="REFUND_REQUEST_REJECTED",
                    entity_type="refund_request",
                    entity_id=req.id,
                    before_state={"status": prev},
                    after_state={"status": req.status, "resolution_note": req.resolution_note},
                    ip_address=ip_address,
                    request_id=req_trace_id,
                    created_at=now,
                )
            )
            if order is not None:
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"refund_request_rejected:{req.id}",
                        payload={
                            "event": "REFUND_REQUEST_REJECTED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "request_number": req.request_number,
                            "resolution_note": req.resolution_note,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )
            result = await self._hydrate_refund_request(repo, req)
            await uow.commit()
            return result

    async def approve_refund_request(
        self,
        *,
        request_id: UUID,
        payload: RefundRequestApproveRequest,
        idempotency_key: str | None,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        req_trace_id: str | None = None,
    ) -> RefundRequestResponse:
        cleaned_key = _normalize_idempotency_key(idempotency_key)
        endpoint = f"POST /api/v1/admin/refund-requests/{request_id}/approve"
        req_hash = _hash_payload(
            {
                "request_id": str(request_id),
                "approved_amount": (
                    f"{payload.approved_amount:.2f}"
                    if payload.approved_amount is not None
                    else None
                ),
                "resolution_note": payload.resolution_note,
            }
        )
        prepared = await self._prepare_or_replay_approval(
            request_id=request_id,
            payload=payload,
            key=cleaned_key,
            endpoint=endpoint,
            request_hash=req_hash,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            ip_address=ip_address,
            req_trace_id=req_trace_id,
        )
        if isinstance(prepared, RefundRequestResponse):
            return prepared

        return await self._execute_and_finalize_refund_request(
            prepared,
            key=cleaned_key,
            endpoint=endpoint,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            ip_address=ip_address,
            req_trace_id=req_trace_id,
        )

    async def retry_refund_request_payout(
        self,
        *,
        request_id: UUID,
        idempotency_key: str | None,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        req_trace_id: str | None = None,
    ) -> RefundRequestResponse:
        cleaned_key = _normalize_idempotency_key(idempotency_key)
        endpoint = f"POST /api/v1/admin/refund-requests/{request_id}/retry-refund"
        req_hash = _hash_payload({"request_id": str(request_id), "action": "retry-refund"})

        now = self._now_fn()
        task: _PendingApprovedRefundTask | None = None
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            existing = await self._claim_idempotency_row(
                repo,
                user_id=actor_user_id,
                endpoint=endpoint,
                key=cleaned_key,
                request_hash=req_hash,
                now=now,
            )
            if existing is not None:
                if existing.status == IdempotencyStatus.COMPLETED.value:
                    if existing.response_status == 422 and isinstance(existing.response_body, dict):
                        err_obj = existing.response_body.get("error") or {}
                        await uow.commit()
                        raise PaymentRejectedError(
                            str(err_obj.get("message") or "Refund was rejected."),
                            code=str(err_obj.get("code") or "REFUND_REJECTED"),
                        )
                    await uow.commit()
                    return RefundRequestResponse.model_validate(existing.response_body)
                if (
                    isinstance(existing.response_body, dict)
                    and "refund_id" in existing.response_body
                ):
                    replayed_or_task = await self._inspect_inflight_refund_request(
                        repo,
                        idem=existing,
                        request_id=request_id,
                        refund_id=UUID(str(existing.response_body["refund_id"])),
                        now=now,
                    )
                    if isinstance(replayed_or_task, RefundRequestResponse):
                        await uow.commit()
                        return replayed_or_task
                    await uow.commit()
                    task = replayed_or_task
                else:
                    await uow.rollback()
                    raise IdempotencyInProgressError()

            if task is None:
                try:
                    order, req = await self._lock_order_then_refund_request(repo, request_id)
                except NotFoundError:
                    await uow.rollback()
                    raise
                if req.status == RefundRequestStatus.REFUNDED.value:
                    resp = await self._hydrate_refund_request(repo, req)
                    await self._complete_idempotency(
                        repo,
                        user_id=actor_user_id,
                        endpoint=endpoint,
                        key=cleaned_key,
                        status_code=200,
                        body=resp.model_dump(mode="json"),
                    )
                    await uow.commit()
                    return resp
                if req.status != RefundRequestStatus.APPROVED.value:
                    await uow.rollback()
                    raise ConflictError(
                        "Only APPROVED refund requests with pending or failed payouts "
                        "can be retried.",
                        code="INVALID_REFUND_REQUEST_STATE",
                    )

                payment = await repo.get_payment_by_order_id(order.id, for_update=True)
                refunds = await repo.list_refunds_for_order(order.id, for_update=True)
                if payment is None:
                    await uow.rollback()
                    raise ConflictError("Order payment not found.", code="INVALID_PAYMENT_STATE")

                linked = next((r for r in refunds if r.id == req.refund_id), None)
                if linked is not None and linked.status == RefundStatus.SUCCEEDED.value:
                    req.status = RefundRequestStatus.REFUNDED.value
                    req.version += 1
                    req.updated_at = now
                    resp = await self._hydrate_refund_request(repo, req)
                    await self._complete_idempotency(
                        repo,
                        user_id=actor_user_id,
                        endpoint=endpoint,
                        key=cleaned_key,
                        status_code=200,
                        body=resp.model_dump(mode="json"),
                    )
                    await uow.commit()
                    return resp

                if linked is not None and linked.status == RefundStatus.PENDING.value:
                    if linked.locked_by and linked.locked_by.startswith("quarantine:"):
                        await uow.rollback()
                        raise ConflictError(
                            "Linked refund is quarantined for amount mismatch.",
                            code="REFUND_AMOUNT_MISMATCH",
                        )
                    if linked.lease_expires_at is not None and linked.lease_expires_at > now:
                        await uow.rollback()
                        raise IdempotencyInProgressError()
                    lease_token = f"retry:{uuid4()}"
                    linked.locked_by = lease_token
                    linked.lease_expires_at = now + _REFUND_LEASE_TTL
                    target_refund = linked
                else:
                    amount_needed = quantize_eur(req.approved_amount or req.requested_amount)
                    remaining = quantize_eur(
                        quantize_eur(payment.amount_captured) - compute_committed_refunds(refunds)
                    )
                    if remaining < amount_needed or amount_needed <= ZERO_EUR:
                        await uow.rollback()
                        raise ValidationDomainError(
                            "Requested refund exceeds remaining captured payment amount.",
                            code="REFUND_EXCEEDS_CAPTURED_AMOUNT",
                        )
                    try:
                        await self._validate_and_allocate_item_approval(
                            repo,
                            order_id=order.id,
                            req=req,
                            approved_amount=amount_needed,
                        )
                    except ValidationDomainError:
                        await uow.rollback()
                        raise
                    lease_token = f"retry:{uuid4()}"
                    target_refund = RefundModel(
                        id=uuid4(),
                        payment_id=payment.id,
                        order_id=order.id,
                        stripe_refund_id=None,
                        amount=amount_needed,
                        reason=f"REFUND_REQUEST:{req.request_number}",
                        status=RefundStatus.PENDING.value,
                        initiated_by_user_id=actor_user_id,
                        locked_by=lease_token,
                        lease_expires_at=now + _REFUND_LEASE_TTL,
                        created_at=now,
                    )
                    await repo.add_refund(target_refund)
                    await repo.flush()
                    req.refund_id = target_refund.id
                    req.approval_idempotency_key = cleaned_key
                    req.version += 1
                    req.updated_at = now

                idem = await repo.get_idempotency_for_update(
                    user_id=actor_user_id, endpoint=endpoint, key=cleaned_key
                )
                if idem is not None:
                    idem.response_body = {
                        "refund_request_id": str(req.id),
                        "refund_id": str(target_refund.id),
                        "order_id": str(order.id),
                    }
                task = _PendingApprovedRefundTask(
                    refund_request_id=req.id,
                    request_number=req.request_number,
                    refund_id=target_refund.id,
                    order_id=order.id,
                    order_number=order.order_number,
                    customer_id=order.customer_id,
                    payment_id=payment.id,
                    payment_intent_id=payment.stripe_payment_intent_id,
                    amount_eur=quantize_eur(target_refund.amount),
                    reason=target_refund.reason,
                    lease_token=lease_token,
                )
                await uow.commit()

        assert task is not None
        return await self._execute_and_finalize_refund_request(
            task,
            key=cleaned_key,
            endpoint=endpoint,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            ip_address=ip_address,
            req_trace_id=req_trace_id,
        )

    async def _claim_idempotency_row(
        self,
        repo: ReturnsRefundsRepository,
        *,
        user_id: UUID,
        endpoint: str,
        key: str,
        request_hash: str,
        now: datetime,
    ) -> IdempotencyKeyModel | None:
        inserted = await repo.try_insert_idempotency_in_progress(
            IdempotencyKeyModel(
                id=uuid4(),
                key=key,
                user_id=user_id,
                endpoint=endpoint,
                request_hash=request_hash,
                status=IdempotencyStatus.IN_PROGRESS.value,
                created_at=now,
                expires_at=now + _IDEMPOTENCY_TTL,
            )
        )
        if inserted:
            return None
        existing = await repo.get_idempotency_for_update(
            user_id=user_id, endpoint=endpoint, key=key
        )
        if existing is None:
            raise IdempotencyInProgressError()
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError()
        if (
            existing.status == IdempotencyStatus.IN_PROGRESS.value
            and existing.expires_at <= now
            and not (
                isinstance(existing.response_body, dict) and "refund_id" in existing.response_body
            )
        ):
            existing.request_hash = request_hash
            existing.status = IdempotencyStatus.IN_PROGRESS.value
            existing.response_status = None
            existing.response_body = None
            existing.created_at = now
            existing.expires_at = now + _IDEMPOTENCY_TTL
            return None
        return existing

    async def _complete_idempotency(
        self,
        repo: ReturnsRefundsRepository,
        *,
        user_id: UUID,
        endpoint: str,
        key: str,
        status_code: int,
        body: dict[str, Any],
    ) -> None:
        idem = await repo.get_idempotency_for_update(user_id=user_id, endpoint=endpoint, key=key)
        if idem is not None:
            idem.status = IdempotencyStatus.COMPLETED.value
            idem.response_status = status_code
            idem.response_body = body

    async def _lock_order_then_refund_request(
        self,
        repo: ReturnsRefundsRepository,
        request_id: UUID,
    ) -> tuple[OrderModel, RefundRequestModel]:
        """Acquire orders FOR UPDATE before locking refund_requests to avoid AB-BA deadlocks."""
        req_meta = await repo.get_refund_request_by_id(request_id, for_update=False)
        if req_meta is None:
            raise NotFoundError("Refund request not found.", code="REFUND_REQUEST_NOT_FOUND")
        order = await repo.get_order_by_id(req_meta.order_id, for_update=True)
        if order is None:
            raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
        req = await repo.get_refund_request_by_id(request_id, for_update=True)
        if req is None:
            raise NotFoundError("Refund request not found.", code="REFUND_REQUEST_NOT_FOUND")
        return order, req

    async def _inspect_inflight_refund_request(
        self,
        repo: ReturnsRefundsRepository,
        *,
        idem: IdempotencyKeyModel,
        request_id: UUID,
        refund_id: UUID,
        now: datetime,
    ) -> RefundRequestResponse | _PendingApprovedRefundTask:
        order, req = await self._lock_order_then_refund_request(repo, request_id)
        payment = await repo.get_payment_by_order_id(order.id, for_update=True)
        refunds = await repo.list_refunds_for_order(order.id, for_update=True)
        target = next((r for r in refunds if r.id == refund_id), None)
        if target is None or payment is None:
            raise IdempotencyInProgressError()

        if target.status == RefundStatus.SUCCEEDED.value:
            if req.status == RefundRequestStatus.APPROVED.value:
                req.status = RefundRequestStatus.REFUNDED.value
                req.version += 1
                req.updated_at = now
            resp = await self._hydrate_refund_request(repo, req)
            idem.status = IdempotencyStatus.COMPLETED.value
            idem.response_status = 200
            idem.response_body = resp.model_dump(mode="json")
            return resp

        if target.status == RefundStatus.FAILED.value:
            idem.status = IdempotencyStatus.COMPLETED.value
            idem.response_status = 422
            idem.response_body = {
                "error": {
                    "code": "REFUND_REJECTED",
                    "message": "Refund was rejected by Stripe.",
                }
            }
            raise PaymentRejectedError("Refund was rejected by Stripe.", code="REFUND_REJECTED")

        if target.locked_by and target.locked_by.startswith("quarantine:"):
            raise ConflictError(
                "Stripe refund amount did not match requested amount; quarantined.",
                code="REFUND_AMOUNT_MISMATCH",
            )

        lease_free = target.lease_expires_at is None or target.lease_expires_at <= now
        if not lease_free:
            raise IdempotencyInProgressError()

        lease_token = f"replay:{uuid4()}"
        target.locked_by = lease_token
        target.lease_expires_at = now + _REFUND_LEASE_TTL
        idem.response_status = None
        return _PendingApprovedRefundTask(
            refund_request_id=req.id,
            request_number=req.request_number,
            refund_id=target.id,
            order_id=order.id,
            order_number=order.order_number,
            customer_id=order.customer_id,
            payment_id=payment.id,
            payment_intent_id=payment.stripe_payment_intent_id,
            amount_eur=quantize_eur(target.amount),
            reason=target.reason,
            lease_token=lease_token,
        )

    async def _validate_and_allocate_item_approval(
        self,
        repo: ReturnsRefundsRepository,
        *,
        order_id: UUID,
        req: RefundRequestModel,
        approved_amount: Decimal,
    ) -> None:
        req_items = await repo.list_refund_request_items(req.id)
        if not req_items:
            return

        order_items = await repo.list_order_items(order_id)
        items_by_id = {item.id: item for item in order_items}
        substitutions = await repo.list_substitutions_for_order(order_id)
        subs_by_item_id = {sub.order_item_id: sub for sub in substitutions}
        existing_rows = await repo.list_refund_request_items_for_order(order_id, for_update=True)
        consumed_approved = compute_item_consumed_refunds_eur(
            existing_rows,
            include_pending_requests=False,
            exclude_request_id=req.id,
        )

        allocations = allocate_approved_amounts_to_items(req_items, approved_amount)
        for line, alloc in allocations:
            order_item = items_by_id.get(line.order_item_id)
            if order_item is None:
                continue
            sub = subs_by_item_id.get(order_item.id)
            line_cap = compute_item_refundable_cap_eur(order_item, sub)
            already_approved = consumed_approved.get(order_item.id, ZERO_EUR)
            remaining_item_cap = max(ZERO_EUR, quantize_eur(line_cap - already_approved))
            if alloc > remaining_item_cap:
                raise ValidationDomainError(
                    f"Approved refund ({alloc:.2f}) exceeds remaining refundable line balance "
                    f"({remaining_item_cap:.2f}) for '{order_item.sku_snapshot}'.",
                    code="EXCEEDS_ITEM_REFUNDABLE_CAP",
                    details=[
                        {
                            "order_item_id": str(order_item.id),
                            "line_cap": f"{line_cap:.2f}",
                            "already_approved_or_refunded": f"{already_approved:.2f}",
                            "remaining_item_refundable": f"{remaining_item_cap:.2f}",
                        }
                    ],
                )
        for line, alloc in allocations:
            line.approved_amount = alloc

    async def _prepare_or_replay_approval(
        self,
        *,
        request_id: UUID,
        payload: RefundRequestApproveRequest,
        key: str,
        endpoint: str,
        request_hash: str,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None,
        req_trace_id: str | None,
    ) -> RefundRequestResponse | _PendingApprovedRefundTask:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            try:
                existing = await self._claim_idempotency_row(
                    repo,
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    key=key,
                    request_hash=request_hash,
                    now=now,
                )
            except (IdempotencyConflictError, IdempotencyInProgressError):
                await uow.rollback()
                raise

            if existing is not None:
                if existing.status == IdempotencyStatus.COMPLETED.value:
                    if existing.response_status == 422 and isinstance(existing.response_body, dict):
                        err_obj = existing.response_body.get("error") or {}
                        await uow.commit()
                        raise PaymentRejectedError(
                            str(err_obj.get("message") or "Refund was rejected."),
                            code=str(err_obj.get("code") or "REFUND_REJECTED"),
                        )
                    await uow.commit()
                    return RefundRequestResponse.model_validate(existing.response_body)
                if (
                    isinstance(existing.response_body, dict)
                    and "refund_id" in existing.response_body
                ):
                    try:
                        out = await self._inspect_inflight_refund_request(
                            repo,
                            idem=existing,
                            request_id=request_id,
                            refund_id=UUID(str(existing.response_body["refund_id"])),
                            now=now,
                        )
                    except PaymentRejectedError:
                        await uow.commit()
                        raise
                    except Exception:
                        await uow.rollback()
                        raise
                    await uow.commit()
                    return out
                await uow.rollback()
                raise IdempotencyInProgressError()

            try:
                order, req = await self._lock_order_then_refund_request(repo, request_id)
            except NotFoundError:
                await uow.rollback()
                raise
            if req.status not in (
                RefundRequestStatus.REQUESTED.value,
                RefundRequestStatus.UNDER_REVIEW.value,
            ):
                await uow.rollback()
                raise ConflictError(
                    f"Refund request cannot be approved in status {req.status}.",
                    code="INVALID_REFUND_REQUEST_STATE",
                )

            if req.requires_return:
                linked_returns = await repo.list_returns_for_refund_request(req.id, for_update=True)
                if not any(
                    r.status in (ReturnStatus.RECEIVED.value, ReturnStatus.INSPECTED.value)
                    for r in linked_returns
                ):
                    await uow.rollback()
                    raise ConflictError(
                        "A linked physical return must be RECEIVED or INSPECTED "
                        "before refund approval.",
                        code="RETURN_REQUIRED_BEFORE_REFUND",
                    )

            validate_order_eligible_for_post_fulfilment(order.status)

            payment = await repo.get_payment_by_order_id(order.id, for_update=True)
            if payment is None or payment.status not in (
                PaymentStatus.SUCCEEDED.value,
                PaymentStatus.PARTIALLY_REFUNDED.value,
                PaymentStatus.REFUNDED.value,
            ):
                await uow.rollback()
                raise ConflictError(
                    "Order does not have a captured payment eligible for refund.",
                    code="INVALID_PAYMENT_STATE",
                )

            refunds = await repo.list_refunds_for_order(order.id, for_update=True)
            committed_or_pending = compute_committed_refunds(refunds)
            captured_eur = quantize_eur(payment.amount_captured)
            remaining = quantize_eur(captured_eur - committed_or_pending)
            approved_amount = (
                quantize_eur(req.requested_amount)
                if payload.approved_amount is None
                else quantize_eur(payload.approved_amount)
            )
            if remaining <= ZERO_EUR or approved_amount <= ZERO_EUR or approved_amount > remaining:
                await uow.rollback()
                raise ValidationDomainError(
                    "Requested refund exceeds remaining captured payment amount.",
                    code="REFUND_EXCEEDS_CAPTURED_AMOUNT",
                    details=[
                        {
                            "amount_captured": f"{captured_eur:.2f}",
                            "committed_or_pending": f"{committed_or_pending:.2f}",
                            "remaining_refundable": f"{max(ZERO_EUR, remaining):.2f}",
                        }
                    ],
                )

            try:
                await self._validate_and_allocate_item_approval(
                    repo,
                    order_id=order.id,
                    req=req,
                    approved_amount=approved_amount,
                )
            except ValidationDomainError:
                await uow.rollback()
                raise

            lease_token = f"approve:{uuid4()}"
            refund = RefundModel(
                id=uuid4(),
                payment_id=payment.id,
                order_id=order.id,
                stripe_refund_id=None,
                amount=approved_amount,
                reason=f"REFUND_REQUEST:{req.request_number}",
                status=RefundStatus.PENDING.value,
                initiated_by_user_id=actor_user_id,
                locked_by=lease_token,
                lease_expires_at=now + _REFUND_LEASE_TTL,
                created_at=now,
            )
            await repo.add_refund(refund)
            await repo.flush()

            prev_status = req.status
            req.status = RefundRequestStatus.APPROVED.value
            req.approved_amount = approved_amount
            req.refund_id = refund.id
            req.approval_idempotency_key = key
            req.approved_by_user_id = actor_user_id
            req.approved_at = now
            if payload.resolution_note is not None:
                req.resolution_note = payload.resolution_note
            req.version += 1
            req.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="REFUND_REQUEST_APPROVED",
                    entity_type="refund_request",
                    entity_id=req.id,
                    before_state={"status": prev_status},
                    after_state={
                        "status": req.status,
                        "refund_id": str(refund.id),
                        "approved_amount": f"{approved_amount:.2f}",
                        "approval_idempotency_key": key,
                    },
                    ip_address=ip_address,
                    request_id=req_trace_id,
                    created_at=now,
                )
            )
            idem = await repo.get_idempotency_for_update(
                user_id=actor_user_id, endpoint=endpoint, key=key
            )
            assert idem is not None
            idem.response_body = {
                "refund_request_id": str(req.id),
                "refund_id": str(refund.id),
                "order_id": str(order.id),
            }
            task = _PendingApprovedRefundTask(
                refund_request_id=req.id,
                request_number=req.request_number,
                refund_id=refund.id,
                order_id=order.id,
                order_number=order.order_number,
                customer_id=order.customer_id,
                payment_id=payment.id,
                payment_intent_id=payment.stripe_payment_intent_id,
                amount_eur=approved_amount,
                reason=refund.reason,
                lease_token=lease_token,
            )
            await uow.commit()
            return task

    async def _execute_and_finalize_refund_request(
        self,
        task: _PendingApprovedRefundTask,
        *,
        key: str,
        endpoint: str,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None,
        req_trace_id: str | None,
    ) -> RefundRequestResponse:
        try:
            stripe_result = await self._payment_gateway.create_refund(
                payment_intent_id=task.payment_intent_id,
                amount_cents=to_stripe_cents(task.amount_eur),
                reason=task.reason,
                idempotency_key=f"refund_{task.refund_id}",
            )
        except (ValidationDomainError, PaymentRejectedError) as exc:
            err_code = getattr(exc, "code", "REFUND_REJECTED")
            err_msg = getattr(exc, "message", str(exc))
            await self._record_rejected_payout(
                task,
                key=key,
                endpoint=endpoint,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                error_code=err_code,
                error_message=err_msg,
                ip_address=ip_address,
                req_trace_id=req_trace_id,
            )
            raise
        except (ExternalServiceUnavailableError, TimeoutError, OSError) as exc:
            async with self._uow_factory() as uow:
                repo = self._repo_factory(uow.session)
                idem = await repo.get_idempotency_for_update(
                    user_id=actor_user_id, endpoint=endpoint, key=key
                )
                if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
                    idem.response_status = 503
                await repo.release_pending_refund_lease(
                    refund_id=task.refund_id, lease_owner=task.lease_token
                )
                await uow.commit()
            raise ExternalServiceUnavailableError(
                "Stripe refund status uncertain; retry or allow reconciliation to settle.",
                code="REFUND_STATUS_UNCERTAIN",
            ) from exc

        classification = classify_stripe_refund_result(
            stripe_result, expected_amount_eur=task.amount_eur
        )
        if classification == "FAILED":
            rejection_msg = f"Stripe refund returned terminal status '{stripe_result.status}'."
            await self._record_rejected_payout(
                task,
                key=key,
                endpoint=endpoint,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                error_code="REFUND_REJECTED",
                error_message=rejection_msg,
                stripe_refund_id=stripe_result.stripe_refund_id,
                ip_address=ip_address,
                req_trace_id=req_trace_id,
            )
            raise PaymentRejectedError(rejection_msg, code="REFUND_REJECTED")

        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            idem = await repo.get_idempotency_for_update(
                user_id=actor_user_id, endpoint=endpoint, key=key
            )
            order = await repo.get_order_by_id(task.order_id, for_update=True)
            req = await repo.get_refund_request_by_id(task.refund_request_id, for_update=True)
            payment = await repo.get_payment_by_order_id(task.order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(task.order_id, for_update=True)

            target_refund = next((r for r in refunds if r.id == task.refund_id), None)
            if req is None or target_refund is None or payment is None:
                await uow.rollback()
                raise NotFoundError("Refund record not found.", code="REFUND_NOT_FOUND")

            if classification == "AMOUNT_MISMATCH":
                if target_refund.status == RefundStatus.PENDING.value:
                    target_refund.locked_by = "quarantine:amount_mismatch"
                    target_refund.lease_expires_at = None
                    await repo.add_audit_log(
                        AuditLogModel(
                            id=uuid4(),
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                            action="REFUND_REQUEST_AMOUNT_MISMATCH",
                            entity_type="refund_request",
                            entity_id=req.id,
                            before_state={
                                "expected_amount_cents": to_stripe_cents(task.amount_eur)
                            },
                            after_state={
                                "refund_id": str(target_refund.id),
                                "stripe_refund_id": stripe_result.stripe_refund_id,
                                "returned_amount_cents": stripe_result.amount_cents,
                            },
                            ip_address=ip_address,
                            request_id=req_trace_id,
                            created_at=now,
                        )
                    )
                if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
                    idem.response_status = 503
                await uow.commit()
                raise ConflictError(
                    "Stripe refund amount did not match approved amount; quarantined.",
                    code="REFUND_AMOUNT_MISMATCH",
                )

            if classification == "PENDING":
                if target_refund.status == RefundStatus.PENDING.value:
                    target_refund.stripe_refund_id = stripe_result.stripe_refund_id
                    target_refund.locked_by = None
                    target_refund.lease_expires_at = None
                if order is not None:
                    await repo.enqueue_outbox_job_idempotent(
                        OutboxJobModel(
                            id=uuid4(),
                            job_type="SEND_EMAIL",
                            dedupe_key=f"refund_request_approved:{req.id}",
                            payload={
                                "event": "REFUND_REQUEST_APPROVED",
                                "order_id": str(order.id),
                                "order_number": order.order_number,
                                "customer_id": str(order.customer_id),
                                "request_number": req.request_number,
                                "refund_amount": f"{task.amount_eur:.2f}",
                            },
                            next_retry_at=now,
                            status="PENDING",
                            attempts=0,
                            max_attempts=5,
                            created_at=now,
                        )
                    )
                if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
                    idem.response_status = 202
                resp = await self._hydrate_refund_request(repo, req)
                await uow.commit()
                return resp

            if target_refund.status == RefundStatus.PENDING.value:
                target_refund.stripe_refund_id = stripe_result.stripe_refund_id
                target_refund.status = RefundStatus.SUCCEEDED.value
                target_refund.locked_by = None
                target_refund.lease_expires_at = None
                recompute_payment_refund_totals(payment, refunds, now=now)
                if order is not None and isinstance(uow.session, AsyncSession):
                    from app.modules.loyalty.service import reverse_earned_points_on_refund_in_tx

                    await reverse_earned_points_on_refund_in_tx(
                        uow.session,
                        order=order,
                        refund=target_refund,
                        now=now,
                    )

            if req.status == RefundRequestStatus.APPROVED.value:
                validate_refund_request_transition(req.status, RefundRequestStatus.REFUNDED)
                req.status = RefundRequestStatus.REFUNDED.value
                req.version += 1
                req.updated_at = now

                if order is not None:
                    await repo.add_order_status_history(
                        OrderStatusHistoryModel(
                            id=uuid4(),
                            order_id=order.id,
                            from_status=order.status,
                            to_status=order.status,
                            changed_by_user_id=actor_user_id,
                            reason=(
                                f"Refund request {task.request_number} settled "
                                f"{task.amount_eur:.2f} EUR ({stripe_result.stripe_refund_id})."
                            ),
                            created_at=now,
                        )
                    )
                    await repo.add_audit_log(
                        AuditLogModel(
                            id=uuid4(),
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                            action="REFUND_REQUEST_REFUNDED",
                            entity_type="refund_request",
                            entity_id=req.id,
                            before_state={"status": RefundRequestStatus.APPROVED.value},
                            after_state={
                                "status": RefundRequestStatus.REFUNDED.value,
                                "refund_id": str(target_refund.id),
                                "stripe_refund_id": stripe_result.stripe_refund_id,
                                "amount": f"{task.amount_eur:.2f}",
                                "payment_status": payment.status,
                            },
                            ip_address=ip_address,
                            request_id=req_trace_id,
                            created_at=now,
                        )
                    )
                    await repo.enqueue_outbox_job_idempotent(
                        OutboxJobModel(
                            id=uuid4(),
                            job_type="SEND_EMAIL",
                            dedupe_key=f"refund_request_completed:{req.id}",
                            payload={
                                "event": "REFUND_REQUEST_COMPLETED",
                                "order_id": str(order.id),
                                "order_number": order.order_number,
                                "customer_id": str(order.customer_id),
                                "request_number": req.request_number,
                                "refund_amount": f"{task.amount_eur:.2f}",
                                "stripe_refund_id": stripe_result.stripe_refund_id,
                            },
                            next_retry_at=now,
                            status="PENDING",
                            attempts=0,
                            max_attempts=5,
                            created_at=now,
                        )
                    )

            resp = await self._hydrate_refund_request(repo, req)
            if idem is not None:
                idem.status = IdempotencyStatus.COMPLETED.value
                idem.response_status = 200
                idem.response_body = resp.model_dump(mode="json")
            await uow.commit()
            return resp

    async def _record_rejected_payout(
        self,
        task: _PendingApprovedRefundTask,
        *,
        key: str,
        endpoint: str,
        actor_user_id: UUID,
        actor_role: str,
        error_code: str,
        error_message: str,
        ip_address: str | None,
        req_trace_id: str | None,
        stripe_refund_id: str | None = None,
    ) -> None:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            idem = await repo.get_idempotency_for_update(
                user_id=actor_user_id, endpoint=endpoint, key=key
            )
            _order = await repo.get_order_by_id(task.order_id, for_update=True)
            _payment = await repo.get_payment_by_order_id(task.order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(task.order_id, for_update=True)
            target = next((r for r in refunds if r.id == task.refund_id), None)
            if target is not None and target.status == RefundStatus.PENDING.value:
                if stripe_refund_id:
                    target.stripe_refund_id = stripe_refund_id
                target.status = RefundStatus.FAILED.value
                target.locked_by = None
                target.lease_expires_at = None
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                        action="REFUND_REQUEST_PAYOUT_FAILED",
                        entity_type="refund_request",
                        entity_id=task.refund_request_id,
                        before_state={"refund_status": RefundStatus.PENDING.value},
                        after_state={
                            "refund_id": str(task.refund_id),
                            "refund_status": RefundStatus.FAILED.value,
                            "error_code": error_code,
                            "error": error_message[:200],
                        },
                        ip_address=ip_address,
                        request_id=req_trace_id,
                        created_at=now,
                    )
                )
            if idem is not None:
                idem.status = IdempotencyStatus.COMPLETED.value
                idem.response_status = 422
                idem.response_body = {"error": {"code": error_code, "message": error_message}}
            await uow.commit()

    async def create_customer_return(
        self,
        *,
        user_id: UUID,
        order_id: UUID,
        payload: ReturnCreateRequest,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ReturnResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            result = await self._create_return_in_tx(
                repo,
                order=order,
                payload=payload,
                actor_user_id=user_id,
                actor_role="CUSTOMER",
                receive_immediately=False,
                now=now,
                ip_address=ip_address,
                request_id=request_id,
            )
            await uow.commit()
            return result

    async def create_admin_return(
        self,
        *,
        order_id: UUID,
        payload: AdminReturnCreateRequest,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ReturnResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            result = await self._create_return_in_tx(
                repo,
                order=order,
                payload=payload,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                receive_immediately=payload.receive_immediately,
                now=now,
                ip_address=ip_address,
                request_id=request_id,
            )
            await uow.commit()
            return result

    async def _create_return_in_tx(
        self,
        repo: ReturnsRefundsRepository,
        *,
        order: OrderModel,
        payload: ReturnCreateRequest,
        actor_user_id: UUID,
        actor_role: str,
        receive_immediately: bool,
        now: datetime,
        ip_address: str | None,
        request_id: str | None,
    ) -> ReturnResponse:
        validate_order_eligible_for_post_fulfilment(order.status)

        if payload.refund_request_id is not None:
            refund_req = await repo.get_refund_request_by_id(
                payload.refund_request_id, for_update=True
            )
            if refund_req is None or refund_req.order_id != order.id:
                raise NotFoundError(
                    "Refund request not found on this order.",
                    code="REFUND_REQUEST_NOT_FOUND",
                )
            if refund_req.status in (
                RefundRequestStatus.CANCELLED.value,
                RefundRequestStatus.REJECTED.value,
            ):
                raise ConflictError(
                    "Cannot attach a return to a cancelled or rejected refund request.",
                    code="INVALID_REFUND_REQUEST_STATE",
                )

        order_items = await repo.list_order_items(order.id)
        items_by_id = {item.id: item for item in order_items}
        substitutions = await repo.list_substitutions_for_order(order.id)
        subs_by_item_id = {sub.order_item_id: sub for sub in substitutions}

        existing_pairs = await repo.list_return_items_for_order(order.id, for_update=True)
        consumed_by_item: dict[UUID, Decimal] = {}
        for parent, ret_item in existing_pairs:
            qty = compute_return_item_consumed_qty(parent, ret_item)
            consumed_by_item[ret_item.order_item_id] = (
                consumed_by_item.get(ret_item.order_item_id, _ZERO_QTY) + qty
            ).quantize(_QTY_SCALE)

        return_id = uuid4()
        ret_items: list[ReturnItemModel] = []
        for entry in payload.items:
            order_item = items_by_id.get(entry.order_item_id)
            if order_item is None:
                raise NotFoundError(
                    f"Order item '{entry.order_item_id}' not found on order.",
                    code="ORDER_ITEM_NOT_FOUND",
                )
            unit = PricingUnit(order_item.pricing_unit)
            req_qty = validate_unit_or_kg_qty(
                entry.requested_qty, unit, label=f"{order_item.sku_snapshot} requested_qty"
            )
            fulfilled = compute_item_fulfilled_qty(order_item)
            already_consumed = consumed_by_item.get(order_item.id, _ZERO_QTY)
            remaining_returnable = max(
                _ZERO_QTY, (fulfilled - already_consumed).quantize(_QTY_SCALE)
            )
            if req_qty > remaining_returnable:
                raise ValidationDomainError(
                    f"Requested return qty ({req_qty}) exceeds remaining returnable qty "
                    f"({remaining_returnable}) for '{order_item.sku_snapshot}'.",
                    code="EXCEEDS_RETURNABLE_QTY",
                    details=[
                        {
                            "order_item_id": str(order_item.id),
                            "fulfilled_qty": str(fulfilled),
                            "already_returned_or_pending_qty": str(already_consumed),
                            "remaining_returnable_qty": str(remaining_returnable),
                        }
                    ],
                )
            sub = subs_by_item_id.get(order_item.id)
            physical_product_id = resolve_physical_delivered_product_id(order_item, sub)
            product = await repo.get_product_by_id(physical_product_id)
            sku_snap = product.sku if product is not None else order_item.sku_snapshot
            name_snap = (
                sub.substitute_name_snapshot
                if sub is not None and physical_product_id == sub.substitute_product_id
                else order_item.product_name_snapshot
            )

            ret_items.append(
                ReturnItemModel(
                    id=uuid4(),
                    return_id=return_id,
                    order_item_id=order_item.id,
                    product_id=physical_product_id,
                    sku_snapshot=sku_snap,
                    product_name_snapshot=name_snap,
                    pricing_unit_snapshot=unit.value,
                    requested_qty=req_qty,
                    received_qty=req_qty if receive_immediately else _ZERO_QTY,
                    restockable_qty=_ZERO_QTY,
                    damaged_qty=_ZERO_QTY,
                    disposed_qty=_ZERO_QTY,
                )
            )

        status_val = (
            ReturnStatus.RECEIVED.value if receive_immediately else ReturnStatus.REQUESTED.value
        )
        ret = ReturnRequestModel(
            id=return_id,
            return_number=_generate_doc_number("RET", now),
            order_id=order.id,
            customer_id=order.customer_id,
            refund_request_id=payload.refund_request_id,
            requested_by_user_id=actor_user_id,
            return_method=payload.return_method.value,
            status=status_val,
            reason=payload.reason,
            authorized_by_user_id=actor_user_id if receive_immediately else None,
            authorized_at=now if receive_immediately else None,
            received_by_user_id=actor_user_id if receive_immediately else None,
            received_at=now if receive_immediately else None,
            notes=payload.notes,
            version=1,
            created_at=now,
            updated_at=now,
        )
        await repo.add_return_request(ret)
        await repo.flush()
        await repo.add_return_items(ret_items)
        await repo.flush()
        await repo.add_audit_log(
            AuditLogModel(
                id=uuid4(),
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                action="RETURN_CREATED",
                entity_type="return_request",
                entity_id=ret.id,
                before_state=None,
                after_state={
                    "return_number": ret.return_number,
                    "order_id": str(order.id),
                    "status": ret.status,
                    "return_method": ret.return_method,
                    "item_count": len(ret_items),
                },
                ip_address=ip_address,
                request_id=request_id,
                created_at=now,
            )
        )
        result = await self._hydrate_return(repo, ret)
        return result

    async def list_customer_order_returns(
        self, *, user_id: UUID, order_id: UUID
    ) -> ReturnListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            order = await repo.get_order_by_id(order_id)
            if order is None or order.customer_id != profile.id:
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")
            rows, total = await repo.list_return_requests(
                order_id=order.id, customer_id=profile.id, limit=100, offset=0
            )
            hydrated = [await self._hydrate_return(repo, r) for r in rows]
            return ReturnListResponse(items=hydrated, total=total, limit=100, offset=0)

    async def cancel_customer_return(
        self,
        *,
        user_id: UUID,
        return_id: UUID,
        payload: ReturnDecisionRequest,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ReturnResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None:
                raise NotFoundError("Return not found.", code="RETURN_NOT_FOUND")
            ret = await repo.get_return_request_by_id(return_id, for_update=True)
            if ret is None or ret.customer_id != profile.id:
                raise NotFoundError("Return not found.", code="RETURN_NOT_FOUND")
            if ret.status not in (
                ReturnStatus.REQUESTED.value,
                ReturnStatus.AUTHORIZED.value,
            ):
                raise InvalidOrderStateTransitionError(
                    f"Cannot cancel return once in status {ret.status}."
                )
            validate_return_transition(ret.status, ReturnStatus.CANCELLED)

            prev = ret.status
            ret.status = ReturnStatus.CANCELLED.value
            ret.cancelled_by_user_id = user_id
            ret.cancelled_at = now
            if payload.note:
                ret.notes = payload.note
            ret.version += 1
            ret.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=user_id,
                    actor_role="CUSTOMER",
                    action="RETURN_CANCELLED",
                    entity_type="return_request",
                    entity_id=ret.id,
                    before_state={"status": prev},
                    after_state={"status": ret.status, "notes": ret.notes},
                    ip_address=ip_address,
                    request_id=request_id,
                    created_at=now,
                )
            )
            order = await repo.get_order_by_id(ret.order_id)
            if order is not None:
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"return_cancelled:{ret.id}",
                        payload={
                            "event": "RETURN_CANCELLED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "return_number": ret.return_number,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )
            result = await self._hydrate_return(repo, ret)
            await uow.commit()
            return result

    async def list_admin_returns(
        self,
        *,
        order_id: UUID | None = None,
        status: ReturnStatus | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> ReturnListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_return_requests(
                order_id=order_id,
                status=status.value if status is not None else None,
                q=q,
                limit=limit,
                offset=offset,
            )
            hydrated = [await self._hydrate_return(repo, r) for r in rows]
            return ReturnListResponse(items=hydrated, total=total, limit=limit, offset=offset)

    async def get_admin_return_detail(self, return_id: UUID) -> ReturnResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            ret = await repo.get_return_request_by_id(return_id)
            if ret is None:
                raise NotFoundError("Return not found.", code="RETURN_NOT_FOUND")
            return await self._hydrate_return(repo, ret)

    async def authorize_return(
        self,
        *,
        return_id: UUID,
        payload: ReturnDecisionRequest,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ReturnResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            ret = await repo.get_return_request_by_id(return_id, for_update=True)
            if ret is None:
                raise NotFoundError("Return not found.", code="RETURN_NOT_FOUND")
            validate_return_transition(ret.status, ReturnStatus.AUTHORIZED)
            order = await repo.get_order_by_id(ret.order_id)

            prev = ret.status
            ret.status = ReturnStatus.AUTHORIZED.value
            ret.authorized_by_user_id = actor_user_id
            ret.authorized_at = now
            if payload.note:
                ret.notes = payload.note
            ret.version += 1
            ret.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="RETURN_AUTHORIZED",
                    entity_type="return_request",
                    entity_id=ret.id,
                    before_state={"status": prev},
                    after_state={"status": ret.status, "notes": ret.notes},
                    ip_address=ip_address,
                    request_id=request_id,
                    created_at=now,
                )
            )
            if order is not None:
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"return_authorized:{ret.id}",
                        payload={
                            "event": "RETURN_AUTHORIZED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "return_number": ret.return_number,
                            "return_method": ret.return_method,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )
            result = await self._hydrate_return(repo, ret)
            await uow.commit()
            return result

    async def reject_return(
        self,
        *,
        return_id: UUID,
        payload: ReturnDecisionRequest,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ReturnResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            ret = await repo.get_return_request_by_id(return_id, for_update=True)
            if ret is None:
                raise NotFoundError("Return not found.", code="RETURN_NOT_FOUND")
            validate_return_transition(ret.status, ReturnStatus.REJECTED)

            prev = ret.status
            ret.status = ReturnStatus.REJECTED.value
            ret.rejected_by_user_id = actor_user_id
            ret.rejected_at = now
            ret.notes = payload.note or "Return declined."
            ret.version += 1
            ret.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="RETURN_REJECTED",
                    entity_type="return_request",
                    entity_id=ret.id,
                    before_state={"status": prev},
                    after_state={"status": ret.status, "notes": ret.notes},
                    ip_address=ip_address,
                    request_id=request_id,
                    created_at=now,
                )
            )
            order = await repo.get_order_by_id(ret.order_id)
            if order is not None:
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"return_rejected:{ret.id}",
                        payload={
                            "event": "RETURN_REJECTED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "return_number": ret.return_number,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )
            result = await self._hydrate_return(repo, ret)
            await uow.commit()
            return result

    async def receive_return(
        self,
        *,
        return_id: UUID,
        payload: ReturnReceiveRequest,
        idempotency_key: str | None,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ReturnResponse:
        cleaned_key = _normalize_idempotency_key(idempotency_key)
        endpoint = f"POST /api/v1/admin/returns/{return_id}/receive"
        req_hash = _hash_payload(
            {
                "return_id": str(return_id),
                "notes": payload.notes,
                "items": [
                    {
                        "return_item_id": str(i.return_item_id),
                        "received_qty": str(i.received_qty),
                    }
                    for i in sorted(payload.items, key=lambda x: str(x.return_item_id))
                ],
            }
        )
        now = self._now_fn()

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            try:
                existing = await self._claim_idempotency_row(
                    repo,
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    key=cleaned_key,
                    request_hash=req_hash,
                    now=now,
                )
            except (IdempotencyConflictError, IdempotencyInProgressError):
                await uow.rollback()
                raise

            if existing is not None:
                if existing.status == IdempotencyStatus.COMPLETED.value:
                    await uow.commit()
                    return ReturnResponse.model_validate(existing.response_body)
                await uow.rollback()
                raise IdempotencyInProgressError()

            ret = await repo.get_return_request_by_id(return_id, for_update=True)
            if ret is None:
                await uow.rollback()
                raise NotFoundError("Return not found.", code="RETURN_NOT_FOUND")
            if ret.receive_idempotency_key == cleaned_key:
                resp = await self._hydrate_return(repo, ret)
                await self._complete_idempotency(
                    repo,
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    key=cleaned_key,
                    status_code=200,
                    body=resp.model_dump(mode="json"),
                )
                await uow.commit()
                return resp

            validate_return_transition(ret.status, ReturnStatus.RECEIVED)
            items = await repo.list_return_items(ret.id, for_update=True)
            items_by_id = {item.id: item for item in items}

            for entry in payload.items:
                item = items_by_id.get(entry.return_item_id)
                if item is None:
                    await uow.rollback()
                    raise NotFoundError(
                        f"Return item '{entry.return_item_id}' not found on return.",
                        code="RETURN_ITEM_NOT_FOUND",
                    )
                unit = PricingUnit(item.pricing_unit_snapshot)
                qty = validate_unit_or_kg_qty(
                    entry.received_qty, unit, label=f"{item.sku_snapshot} received_qty"
                )
                if qty > item.requested_qty:
                    await uow.rollback()
                    raise ValidationDomainError(
                        f"Received qty ({qty}) exceeds requested qty ({item.requested_qty}) "
                        f"for SKU '{item.sku_snapshot}'.",
                        code="EXCEEDS_REQUESTED_QTY",
                    )
                item.received_qty = qty

            prev = ret.status
            ret.status = ReturnStatus.RECEIVED.value
            ret.receive_idempotency_key = cleaned_key
            ret.received_by_user_id = actor_user_id
            ret.received_at = now
            if payload.notes is not None:
                ret.notes = payload.notes
            ret.version += 1
            ret.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="RETURN_RECEIVED",
                    entity_type="return_request",
                    entity_id=ret.id,
                    before_state={"status": prev},
                    after_state={
                        "status": ret.status,
                        "received_items": [
                            {"return_item_id": str(i.id), "received_qty": str(i.received_qty)}
                            for i in items
                        ],
                    },
                    ip_address=ip_address,
                    request_id=request_id,
                    created_at=now,
                )
            )
            order = await repo.get_order_by_id(ret.order_id)
            if order is not None:
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"return_received:{ret.id}",
                        payload={
                            "event": "RETURN_RECEIVED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "return_number": ret.return_number,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )
            resp = await self._hydrate_return(repo, ret)
            await self._complete_idempotency(
                repo,
                user_id=actor_user_id,
                endpoint=endpoint,
                key=cleaned_key,
                status_code=200,
                body=resp.model_dump(mode="json"),
            )
            await uow.commit()
            return resp

    async def inspect_return(
        self,
        *,
        return_id: UUID,
        payload: ReturnInspectRequest,
        idempotency_key: str | None,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> ReturnResponse:
        cleaned_key = _normalize_idempotency_key(idempotency_key)
        endpoint = f"POST /api/v1/admin/returns/{return_id}/inspect"
        req_hash = _hash_payload(
            {
                "return_id": str(return_id),
                "inspection_notes": payload.inspection_notes,
                "items": [
                    {
                        "return_item_id": str(i.return_item_id),
                        "restockable_qty": str(i.restockable_qty),
                        "damaged_qty": str(i.damaged_qty),
                        "disposed_qty": str(i.disposed_qty),
                        "inspection_note": i.inspection_note,
                    }
                    for i in sorted(payload.items, key=lambda x: str(x.return_item_id))
                ],
            }
        )
        now = self._now_fn()

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            try:
                existing = await self._claim_idempotency_row(
                    repo,
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    key=cleaned_key,
                    request_hash=req_hash,
                    now=now,
                )
            except (IdempotencyConflictError, IdempotencyInProgressError):
                await uow.rollback()
                raise

            if existing is not None:
                if existing.status == IdempotencyStatus.COMPLETED.value:
                    await uow.commit()
                    return ReturnResponse.model_validate(existing.response_body)
                await uow.rollback()
                raise IdempotencyInProgressError()

            ret = await repo.get_return_request_by_id(return_id, for_update=True)
            if ret is None:
                await uow.rollback()
                raise NotFoundError("Return not found.", code="RETURN_NOT_FOUND")
            if ret.inspect_idempotency_key == cleaned_key:
                resp = await self._hydrate_return(repo, ret)
                await self._complete_idempotency(
                    repo,
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    key=cleaned_key,
                    status_code=200,
                    body=resp.model_dump(mode="json"),
                )
                await uow.commit()
                return resp

            validate_return_transition(ret.status, ReturnStatus.INSPECTED)
            order = await repo.get_order_by_id(ret.order_id, for_update=True)
            items = await repo.list_return_items(ret.id, for_update=True)

            received_items = [item for item in items if item.received_qty > _ZERO_QTY]
            payload_by_id = {entry.return_item_id: entry for entry in payload.items}
            if set(payload_by_id.keys()) != {item.id for item in received_items}:
                await uow.rollback()
                raise ValidationDomainError(
                    "Inspection payload must classify every received return item.",
                    code="INCOMPLETE_RETURN_INSPECTION",
                )

            validated_updates: list[
                tuple[ReturnItemModel, Decimal, Decimal, Decimal, str | None]
            ] = []
            for item in received_items:
                entry = payload_by_id[item.id]
                restock, damaged, disposed = validate_inspection_breakdown(
                    received_qty=item.received_qty,
                    restockable_qty=entry.restockable_qty,
                    damaged_qty=entry.damaged_qty,
                    disposed_qty=entry.disposed_qty,
                    pricing_unit=PricingUnit(item.pricing_unit_snapshot),
                    sku=item.sku_snapshot,
                )
                validated_updates.append((item, restock, damaged, disposed, entry.inspection_note))

            restock_product_ids = sorted(
                {
                    item.product_id
                    for item, restock, _, _, _ in validated_updates
                    if restock > _ZERO_QTY
                }
            )
            locked_inventory = await repo.lock_inventory_items_ordered(restock_product_ids)
            if len(locked_inventory) != len(restock_product_ids):
                await uow.rollback()
                raise NotFoundError(
                    "Inventory record missing for restocked return item.",
                    code="INVENTORY_ITEM_NOT_FOUND",
                )

            movements: list[InventoryMovementModel] = []
            for item, restock, damaged, disposed, note in sorted(
                validated_updates, key=lambda t: t[0].product_id
            ):
                item.restockable_qty = restock
                item.damaged_qty = damaged
                item.disposed_qty = disposed
                item.inspection_note = note

                if restock > _ZERO_QTY:
                    inv = locked_inventory[item.product_id]
                    inv.on_hand_qty = (inv.on_hand_qty + restock).quantize(_QTY_SCALE)
                    inv.version = (inv.version or 0) + 1
                    inv.updated_at = now
                    order_num = order.order_number if order is not None else str(ret.order_id)
                    move_note = f"Return {ret.return_number} · Order {order_num}"
                    if note:
                        move_note = f"{move_note}: {note}"[:300]
                    movements.append(
                        InventoryMovementModel(
                            id=uuid4(),
                            product_id=item.product_id,
                            delta_qty=restock,
                            reason=InventoryMovementReason.RETURN_RESTOCK.value,
                            reference_id=ret.id,
                            note=move_note,
                            actor_user_id=actor_user_id,
                            created_at=now,
                        )
                    )

            if movements:
                await repo.add_inventory_movements(movements)

            prev = ret.status
            ret.status = ReturnStatus.INSPECTED.value
            ret.inspect_idempotency_key = cleaned_key
            ret.inspected_by_user_id = actor_user_id
            ret.inspected_at = now
            if payload.inspection_notes is not None:
                ret.inspection_notes = payload.inspection_notes
            ret.version += 1
            ret.updated_at = now

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="RETURN_INSPECTED",
                    entity_type="return_request",
                    entity_id=ret.id,
                    before_state={"status": prev},
                    after_state={
                        "status": ret.status,
                        "restocked_movements": len(movements),
                        "items": [
                            {
                                "return_item_id": str(i.id),
                                "product_id": str(i.product_id),
                                "restockable_qty": str(i.restockable_qty),
                                "damaged_qty": str(i.damaged_qty),
                                "disposed_qty": str(i.disposed_qty),
                            }
                            for i in received_items
                        ],
                    },
                    ip_address=ip_address,
                    request_id=request_id,
                    created_at=now,
                )
            )
            if order is not None:
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"return_inspected:{ret.id}",
                        payload={
                            "event": "RETURN_INSPECTED",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "return_number": ret.return_number,
                        },
                        next_retry_at=now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=now,
                    )
                )

            resp = await self._hydrate_return(repo, ret)
            await self._complete_idempotency(
                repo,
                user_id=actor_user_id,
                endpoint=endpoint,
                key=cleaned_key,
                status_code=200,
                body=resp.model_dump(mode="json"),
            )
            await uow.commit()
            return resp
