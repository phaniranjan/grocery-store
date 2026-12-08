import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    IdempotencyConflictError,
    IdempotencyInProgressError,
    NotFoundError,
    PaymentRejectedError,
    ValidationDomainError,
)
from app.core.money import ZERO_EUR, quantize_eur, to_stripe_cents
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.checkout.gateway import StripeOperationsGateway
from app.modules.checkout.models import IdempotencyKeyModel, IdempotencyStatus
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import OrderStatusHistoryModel
from app.modules.payments.models import PaymentModel, PaymentStatus, RefundModel, RefundStatus
from app.modules.payments.repository import (
    PaymentWebhookRepository,
    SqlAlchemyPaymentWebhookRepository,
)
from app.modules.payments.schemas import AdminManualRefundRequest, AdminManualRefundResponse
from app.modules.payments.transitions import (
    classify_stripe_refund_result,
    compute_committed_refunds,
    recompute_payment_refund_totals,
)

_IDEMPOTENCY_TTL = timedelta(hours=24)
_REFUND_LEASE_TTL = timedelta(seconds=120)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _endpoint_key(order_id: UUID) -> str:
    return f"POST /api/v1/admin/orders/{order_id}/refunds"


def _compute_request_hash(order_id: UUID, payload: AdminManualRefundRequest) -> str:
    canonical = {
        "order_id": str(order_id),
        "amount": f"{payload.amount:.2f}" if payload.amount is not None else None,
        "reason": payload.reason,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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


@dataclass(frozen=True, slots=True)
class _PendingManualRefundTask:
    refund_id: UUID
    order_id: UUID
    order_number: str
    customer_id: UUID
    payment_id: UUID
    payment_intent_id: str
    amount_eur: Decimal
    reason: str
    lease_token: str
    created_at: datetime
    initiated_by_user_id: UUID | None


def _build_response(
    *,
    refund: RefundModel,
    payment: PaymentModel,
    refunds: list[RefundModel],
) -> AdminManualRefundResponse:
    committed_or_pending = compute_committed_refunds(refunds)
    remaining = max(
        ZERO_EUR,
        quantize_eur(quantize_eur(payment.amount_captured) - committed_or_pending),
    )
    return AdminManualRefundResponse(
        refund_id=refund.id,
        order_id=refund.order_id,
        payment_id=payment.id,
        stripe_refund_id=refund.stripe_refund_id,
        amount=quantize_eur(refund.amount),
        reason=refund.reason,
        status=RefundStatus(refund.status),
        payment_status=PaymentStatus(payment.status),
        amount_captured=quantize_eur(payment.amount_captured),
        amount_refunded=quantize_eur(payment.amount_refunded),
        remaining_refundable_amount=remaining,
        initiated_by_user_id=refund.initiated_by_user_id,
        created_at=refund.created_at,
    )


class AdminRefundService:
    """Concurrency-safe admin manual refund service locking payments FOR UPDATE."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        payment_gateway: StripeOperationsGateway,
        repo_factory: Callable[[AsyncSession], PaymentWebhookRepository] = (
            SqlAlchemyPaymentWebhookRepository
        ),
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._payment_gateway = payment_gateway
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def issue_manual_refund(
        self,
        *,
        order_id: UUID,
        payload: AdminManualRefundRequest,
        idempotency_key: str | None,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AdminManualRefundResponse:
        """Issue an idempotent full or partial refund guarded by payments FOR UPDATE."""
        cleaned_key = _normalize_idempotency_key(idempotency_key)
        endpoint = _endpoint_key(order_id)
        request_hash = _compute_request_hash(order_id, payload)

        prepared = await self._prepare_or_replay(
            order_id=order_id,
            payload=payload,
            key=cleaned_key,
            endpoint=endpoint,
            request_hash=request_hash,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            ip_address=ip_address,
            request_id=request_id,
        )
        if isinstance(prepared, AdminManualRefundResponse):
            return prepared

        return await self._execute_and_finalize(
            prepared,
            key=cleaned_key,
            endpoint=endpoint,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            ip_address=ip_address,
            request_id=request_id,
        )

    async def _prepare_or_replay(
        self,
        *,
        order_id: UUID,
        payload: AdminManualRefundRequest,
        key: str,
        endpoint: str,
        request_hash: str,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None,
        request_id: str | None,
    ) -> AdminManualRefundResponse | _PendingManualRefundTask:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            inserted = await repo.try_insert_idempotency_in_progress(
                IdempotencyKeyModel(
                    id=uuid4(),
                    key=key,
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    request_hash=request_hash,
                    status=IdempotencyStatus.IN_PROGRESS.value,
                    created_at=now,
                    expires_at=now + _IDEMPOTENCY_TTL,
                )
            )
            if not inserted:
                existing = await repo.get_idempotency_for_update(
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    key=key,
                )
                if existing is not None:
                    if existing.request_hash != request_hash:
                        await uow.rollback()
                        raise IdempotencyConflictError()

                    if existing.status == IdempotencyStatus.COMPLETED.value:
                        if (
                            existing.response_status == 422
                            and isinstance(existing.response_body, dict)
                            and isinstance(existing.response_body.get("error"), dict)
                        ):
                            err_obj = existing.response_body["error"]
                            await uow.commit()
                            raise PaymentRejectedError(
                                str(err_obj.get("message") or "Refund was rejected."),
                                code=str(err_obj.get("code") or "REFUND_REJECTED"),
                            )
                        await uow.commit()
                        return AdminManualRefundResponse.model_validate(existing.response_body)

                    # Existing IN_PROGRESS record: inspect linked refund_id if present
                    body = existing.response_body
                    if isinstance(body, dict) and "refund_id" in body:
                        refund_id = UUID(str(body["refund_id"]))
                        order = await repo.get_order_by_id(order_id, for_update=True)
                        payment = await repo.get_payment_by_order_id(order_id, for_update=True)
                        refunds = await repo.list_refunds_for_order(order_id, for_update=True)
                        target = next((r for r in refunds if r.id == refund_id), None)
                        if target is not None and payment is not None:
                            if target.status == RefundStatus.SUCCEEDED.value:
                                resp = _build_response(
                                    refund=target, payment=payment, refunds=refunds
                                )
                                existing.status = IdempotencyStatus.COMPLETED.value
                                existing.response_status = 201
                                existing.response_body = resp.model_dump(mode="json")
                                await uow.commit()
                                return resp
                            if target.status == RefundStatus.FAILED.value:
                                existing.status = IdempotencyStatus.COMPLETED.value
                                existing.response_status = 422
                                existing.response_body = {
                                    "error": {
                                        "code": "REFUND_REJECTED",
                                        "message": "Manual refund was rejected by Stripe.",
                                    }
                                }
                                await uow.commit()
                                raise PaymentRejectedError(
                                    "Manual refund was rejected by Stripe.",
                                    code="REFUND_REJECTED",
                                )

                            if target.locked_by is not None and target.locked_by.startswith(
                                "quarantine:"
                            ):
                                await uow.rollback()
                                raise ConflictError(
                                    "Stripe refund amount did not match requested amount; "
                                    "refund preserved pending for reconciliation.",
                                    code="REFUND_AMOUNT_MISMATCH",
                                )

                            lease_free = target.lease_expires_at is None or (
                                target.lease_expires_at <= now
                            )
                            if lease_free and order is not None:
                                lease_token = f"direct:{uuid4()}"
                                target.locked_by = lease_token
                                target.lease_expires_at = now + _REFUND_LEASE_TTL
                                existing.response_status = None
                                task = _PendingManualRefundTask(
                                    refund_id=target.id,
                                    order_id=order.id,
                                    order_number=order.order_number,
                                    customer_id=order.customer_id,
                                    payment_id=payment.id,
                                    payment_intent_id=payment.stripe_payment_intent_id,
                                    amount_eur=quantize_eur(target.amount),
                                    reason=target.reason,
                                    lease_token=lease_token,
                                    created_at=target.created_at,
                                    initiated_by_user_id=target.initiated_by_user_id,
                                )
                                await uow.commit()
                                return task

                        await uow.rollback()
                        raise IdempotencyInProgressError()

                    if existing.expires_at <= now:
                        existing.request_hash = request_hash
                        existing.status = IdempotencyStatus.IN_PROGRESS.value
                        existing.response_status = None
                        existing.response_body = None
                        existing.created_at = now
                        existing.expires_at = now + _IDEMPOTENCY_TTL
                    else:
                        await uow.rollback()
                        raise IdempotencyInProgressError()
            else:
                existing = await repo.get_idempotency_for_update(
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    key=key,
                )

            assert existing is not None
            order = await repo.get_order_by_id(order_id, for_update=True)
            if order is None:
                await uow.rollback()
                raise NotFoundError("Order not found.", code="ORDER_NOT_FOUND")

            payment = await repo.get_payment_by_order_id(order_id, for_update=True)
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

            refunds = await repo.list_refunds_for_order(order_id, for_update=True)
            committed_or_pending = compute_committed_refunds(refunds)
            captured_eur = quantize_eur(payment.amount_captured)
            remaining = quantize_eur(captured_eur - committed_or_pending)
            refund_amount = remaining if payload.amount is None else quantize_eur(payload.amount)

            if remaining <= ZERO_EUR or refund_amount <= ZERO_EUR or refund_amount > remaining:
                err_details = [
                    {
                        "amount_captured": f"{captured_eur:.2f}",
                        "committed_or_pending": f"{committed_or_pending:.2f}",
                        "remaining_refundable": f"{max(ZERO_EUR, remaining):.2f}",
                    }
                ]
                await uow.rollback()
                raise ValidationDomainError(
                    "Requested refund exceeds remaining captured payment amount.",
                    code="REFUND_EXCEEDS_CAPTURED_AMOUNT",
                    details=err_details,
                )

            lease_token = f"direct:{uuid4()}"
            refund = RefundModel(
                id=uuid4(),
                payment_id=payment.id,
                order_id=order.id,
                stripe_refund_id=None,
                amount=refund_amount,
                reason=payload.reason,
                status=RefundStatus.PENDING.value,
                initiated_by_user_id=actor_user_id,
                locked_by=lease_token,
                lease_expires_at=now + _REFUND_LEASE_TTL,
                created_at=now,
            )
            await repo.add_refund(refund)
            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="ADMIN_MANUAL_REFUND_REQUESTED",
                    entity_type="order",
                    entity_id=order.id,
                    before_state={
                        "payment_status": payment.status,
                        "amount_refunded": f"{payment.amount_refunded:.2f}",
                    },
                    after_state={
                        "refund_id": str(refund.id),
                        "amount": f"{refund_amount:.2f}",
                        "reason": payload.reason,
                        "refund_status": RefundStatus.PENDING.value,
                    },
                    ip_address=ip_address,
                    request_id=request_id,
                    created_at=now,
                )
            )
            existing.response_body = {
                "refund_id": str(refund.id),
                "order_id": str(order.id),
            }
            task = _PendingManualRefundTask(
                refund_id=refund.id,
                order_id=order.id,
                order_number=order.order_number,
                customer_id=order.customer_id,
                payment_id=payment.id,
                payment_intent_id=payment.stripe_payment_intent_id,
                amount_eur=refund_amount,
                reason=payload.reason,
                lease_token=lease_token,
                created_at=now,
                initiated_by_user_id=actor_user_id,
            )
            await uow.commit()
            return task

    async def _execute_and_finalize(
        self,
        task: _PendingManualRefundTask,
        *,
        key: str,
        endpoint: str,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None,
        request_id: str | None,
    ) -> AdminManualRefundResponse:
        try:
            stripe_result = await self._payment_gateway.create_refund(
                payment_intent_id=task.payment_intent_id,
                amount_cents=to_stripe_cents(task.amount_eur),
                reason=task.reason,
                idempotency_key=f"refund_{task.refund_id}",
            )
        except ValidationDomainError as exc:
            await self._record_rejected_refund(
                task,
                key=key,
                endpoint=endpoint,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                error_code=exc.code,
                error_message=exc.message,
                ip_address=ip_address,
                request_id=request_id,
            )
            raise
        except (ExternalServiceUnavailableError, TimeoutError, OSError) as exc:
            async with self._uow_factory() as uow:
                repo = self._repo_factory(uow.session)
                idem = await repo.get_idempotency_for_update(
                    user_id=actor_user_id,
                    endpoint=endpoint,
                    key=key,
                )
                if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
                    idem.response_status = 503
                await repo.release_pending_refund_lease(
                    refund_id=task.refund_id,
                    lease_owner=task.lease_token,
                )
                await uow.commit()
            raise ExternalServiceUnavailableError(
                "Stripe refund status uncertain; retry with the same Idempotency-Key "
                "or allow background recovery to reconcile.",
                code="REFUND_STATUS_UNCERTAIN",
            ) from exc

        classification = classify_stripe_refund_result(
            stripe_result,
            expected_amount_eur=task.amount_eur,
        )
        if classification == "FAILED":
            rejection_msg = f"Stripe refund returned terminal status '{stripe_result.status}'."
            await self._record_rejected_refund(
                task,
                key=key,
                endpoint=endpoint,
                actor_user_id=actor_user_id,
                actor_role=actor_role,
                error_code="REFUND_REJECTED",
                error_message=rejection_msg,
                stripe_refund_id=stripe_result.stripe_refund_id,
                ip_address=ip_address,
                request_id=request_id,
            )
            raise PaymentRejectedError(rejection_msg, code="REFUND_REJECTED")

        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            idem = await repo.get_idempotency_for_update(
                user_id=actor_user_id,
                endpoint=endpoint,
                key=key,
            )
            order = await repo.get_order_by_id(task.order_id, for_update=True)
            payment = await repo.get_payment_by_order_id(task.order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(task.order_id, for_update=True)

            target_refund = next((r for r in refunds if r.id == task.refund_id), None)
            if target_refund is None or payment is None:
                await uow.rollback()
                raise NotFoundError("Refund record not found.", code="REFUND_NOT_FOUND")

            if classification == "AMOUNT_MISMATCH":
                if target_refund.status == RefundStatus.PENDING.value:
                    target_refund.locked_by = "quarantine:amount_mismatch"
                    target_refund.lease_expires_at = None
                    if order is not None:
                        await repo.add_audit_log(
                            AuditLogModel(
                                id=uuid4(),
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                action="ADMIN_MANUAL_REFUND_AMOUNT_MISMATCH",
                                entity_type="order",
                                entity_id=order.id,
                                before_state={
                                    "expected_amount_cents": to_stripe_cents(task.amount_eur),
                                },
                                after_state={
                                    "refund_id": str(target_refund.id),
                                    "stripe_refund_id": stripe_result.stripe_refund_id,
                                    "returned_amount_cents": stripe_result.amount_cents,
                                    "returned_status": stripe_result.status,
                                },
                                ip_address=ip_address,
                                request_id=request_id,
                                created_at=now,
                            )
                        )
                if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
                    idem.response_status = 503
                await uow.commit()
                raise ConflictError(
                    "Stripe refund amount did not match requested amount; "
                    "refund preserved pending for reconciliation.",
                    code="REFUND_AMOUNT_MISMATCH",
                )

            if classification == "PENDING":
                if target_refund.status == RefundStatus.PENDING.value:
                    target_refund.stripe_refund_id = stripe_result.stripe_refund_id
                    target_refund.locked_by = None
                    target_refund.lease_expires_at = None
                    if order is not None:
                        await repo.add_audit_log(
                            AuditLogModel(
                                id=uuid4(),
                                actor_user_id=actor_user_id,
                                actor_role=actor_role,
                                action="ADMIN_MANUAL_REFUND_PENDING",
                                entity_type="order",
                                entity_id=order.id,
                                before_state={"refund_status": RefundStatus.PENDING.value},
                                after_state={
                                    "refund_id": str(target_refund.id),
                                    "stripe_refund_id": stripe_result.stripe_refund_id,
                                    "provider_status": stripe_result.status,
                                    "amount": f"{task.amount_eur:.2f}",
                                },
                                ip_address=ip_address,
                                request_id=request_id,
                                created_at=now,
                            )
                        )
                if idem is not None and idem.status == IdempotencyStatus.IN_PROGRESS.value:
                    idem.response_status = 202
                response = _build_response(refund=target_refund, payment=payment, refunds=refunds)
                await uow.commit()
                return response

            before_state = {
                "payment_status": payment.status,
                "amount_refunded": f"{payment.amount_refunded:.2f}",
                "refund_status": target_refund.status,
            }
            if target_refund.status == RefundStatus.PENDING.value:
                target_refund.stripe_refund_id = stripe_result.stripe_refund_id
                target_refund.status = RefundStatus.SUCCEEDED.value
                target_refund.locked_by = None
                target_refund.lease_expires_at = None

                recompute_payment_refund_totals(payment, refunds, now=now)

                if order is not None:
                    if isinstance(uow.session, AsyncSession):
                        from app.modules.loyalty.service import (
                            reverse_earned_points_on_refund_in_tx,
                        )

                        await reverse_earned_points_on_refund_in_tx(
                            uow.session,
                            order=order,
                            refund=target_refund,
                            now=now,
                        )
                    await repo.add_order_status_history(
                        OrderStatusHistoryModel(
                            id=uuid4(),
                            order_id=order.id,
                            from_status=order.status,
                            to_status=order.status,
                            changed_by_user_id=actor_user_id,
                            reason=(
                                f"Manual refund of {task.amount_eur:.2f} EUR "
                                f"({stripe_result.stripe_refund_id}): {task.reason}"
                            ),
                            created_at=now,
                        )
                    )
                    await repo.add_audit_log(
                        AuditLogModel(
                            id=uuid4(),
                            actor_user_id=actor_user_id,
                            actor_role=actor_role,
                            action="ADMIN_MANUAL_REFUND_SUCCEEDED",
                            entity_type="order",
                            entity_id=order.id,
                            before_state=before_state,
                            after_state={
                                "refund_id": str(target_refund.id),
                                "stripe_refund_id": stripe_result.stripe_refund_id,
                                "amount": f"{task.amount_eur:.2f}",
                                "reason": task.reason,
                                "payment_status": payment.status,
                                "amount_refunded": f"{payment.amount_refunded:.2f}",
                            },
                            ip_address=ip_address,
                            request_id=request_id,
                            created_at=now,
                        )
                    )
                    await repo.enqueue_outbox_job_idempotent(
                        OutboxJobModel(
                            id=uuid4(),
                            job_type="SEND_EMAIL",
                            dedupe_key=f"manual_refund:{target_refund.id}",
                            payload={
                                "event": "ORDER_MANUAL_REFUND",
                                "order_id": str(order.id),
                                "order_number": order.order_number,
                                "customer_id": str(order.customer_id),
                                "refund_amount": f"{task.amount_eur:.2f}",
                                "stripe_refund_id": stripe_result.stripe_refund_id,
                                "reason": task.reason,
                            },
                            next_retry_at=now,
                            status="PENDING",
                            attempts=0,
                            max_attempts=5,
                            created_at=now,
                        )
                    )

            response = _build_response(refund=target_refund, payment=payment, refunds=refunds)
            if idem is not None:
                idem.status = IdempotencyStatus.COMPLETED.value
                idem.response_status = 201
                idem.response_body = response.model_dump(mode="json")
            await uow.commit()
            return response

    async def _record_rejected_refund(
        self,
        task: _PendingManualRefundTask,
        *,
        key: str,
        endpoint: str,
        actor_user_id: UUID,
        actor_role: str,
        error_code: str,
        error_message: str,
        ip_address: str | None,
        request_id: str | None,
        stripe_refund_id: str | None = None,
    ) -> None:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            idem = await repo.get_idempotency_for_update(
                user_id=actor_user_id,
                endpoint=endpoint,
                key=key,
            )
            _order = await repo.get_order_by_id(task.order_id, for_update=True)
            _payment = await repo.get_payment_by_order_id(task.order_id, for_update=True)
            refunds = await repo.list_refunds_for_order(task.order_id, for_update=True)
            target = next((r for r in refunds if r.id == task.refund_id), None)
            if target is not None and target.status == RefundStatus.PENDING.value:
                if stripe_refund_id is not None:
                    target.stripe_refund_id = stripe_refund_id
                target.status = RefundStatus.FAILED.value
                target.locked_by = None
                target.lease_expires_at = None
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=actor_user_id,
                        actor_role=actor_role,
                        action="ADMIN_MANUAL_REFUND_FAILED",
                        entity_type="order",
                        entity_id=task.order_id,
                        before_state={"refund_status": RefundStatus.PENDING.value},
                        after_state={
                            "refund_id": str(task.refund_id),
                            "refund_status": RefundStatus.FAILED.value,
                            "error_code": error_code,
                            "error": error_message,
                        },
                        ip_address=ip_address,
                        request_id=request_id,
                        created_at=now,
                    )
                )
            if idem is not None:
                idem.status = IdempotencyStatus.COMPLETED.value
                idem.response_status = 422
                idem.response_body = {
                    "error": {
                        "code": error_code,
                        "message": error_message,
                    }
                }
            await uow.commit()
