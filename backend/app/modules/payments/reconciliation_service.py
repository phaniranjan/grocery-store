import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    ValidationDomainError,
)
from app.core.money import ZERO_EUR, from_stripe_cents, quantize_eur, to_stripe_cents
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel
from app.modules.checkout.gateway import (
    StripePaymentIntentSnapshot,
    StripeReconciliationGateway,
    StripeRefundSnapshot,
)
from app.modules.notifications.models import OutboxJobModel
from app.modules.orders.models import OrderStatusHistoryModel
from app.modules.payments.models import (
    PaymentStatus,
    ReconciliationRunModel,
    ReconciliationRunStatus,
    RefundModel,
    RefundStatus,
)
from app.modules.payments.repository import (
    ReconciliationRepository,
    SqlAlchemyPaymentWebhookRepository,
)
from app.modules.payments.schemas import ReconciliationRunListResponse, ReconciliationRunResponse
from app.modules.payments.transitions import recompute_payment_refund_totals

logger = logging.getLogger(__name__)

_SETTLED_PAYMENT_STATUSES = frozenset(
    {
        PaymentStatus.SUCCEEDED.value,
        PaymentStatus.PARTIALLY_REFUNDED.value,
        PaymentStatus.REFUNDED.value,
    }
)
DEFAULT_RECONCILIATION_LEASE_TTL = timedelta(minutes=5)


def _is_refund_lease_free(refund: RefundModel, now: datetime) -> bool:
    if refund.locked_by is not None and refund.locked_by.startswith("quarantine:"):
        return False
    if refund.locked_by is None and refund.lease_expires_at is None:
        return True
    return refund.lease_expires_at is not None and refund.lease_expires_at <= now


def _utc_now() -> datetime:
    return datetime.now(UTC)


def default_daily_reconciliation_window(now: datetime) -> tuple[datetime, datetime]:
    """Compute the prior completed 24h UTC day window [yesterday 00:00Z, today 00:00Z)."""
    today_midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today_midnight - timedelta(days=1), today_midnight


def _parse_iso_dt(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    if isinstance(raw, str) and raw.strip():
        parsed = datetime.fromisoformat(raw.strip())
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _parse_refund_uuid_from_idem_key(idem_key: str | None) -> UUID | None:
    if not idem_key or not idem_key.startswith("refund_"):
        return None
    suffix = idem_key.removeprefix("refund_")
    try:
        return UUID(suffix)
    except ValueError:
        return None


def _to_run_response(model: ReconciliationRunModel) -> ReconciliationRunResponse:
    discrepancies: list[dict[str, object]] = (
        [dict(item) for item in model.discrepancies_json]
        if isinstance(model.discrepancies_json, list)
        else []
    )
    summary: dict[str, object] = (
        dict(model.summary_json) if isinstance(model.summary_json, dict) else {}
    )
    return ReconciliationRunResponse(
        id=model.id,
        period_start=model.period_start,
        period_end=model.period_end,
        stripe_net_eur=quantize_eur(model.stripe_net_eur),
        ledger_net_eur=quantize_eur(model.ledger_net_eur),
        discrepancy_count=model.discrepancy_count,
        discrepancies=discrepancies,
        summary=summary,
        status=model.status,
        started_at=model.started_at,
        completed_at=model.completed_at,
        error_message=model.error_message,
        created_at=model.created_at,
    )


class StripeReconciliationService:
    """Daily Stripe vs. PostgreSQL payment & refund reconciliation orchestrator."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        gateway: StripeReconciliationGateway,
        repo_factory: Callable[[AsyncSession], ReconciliationRepository] = (
            SqlAlchemyPaymentWebhookRepository
        ),
        alert_email: str | None = None,
        lease_ttl: timedelta = DEFAULT_RECONCILIATION_LEASE_TTL,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._gateway = gateway
        self._repo_factory = repo_factory
        self._alert_email = alert_email.strip() if alert_email and alert_email.strip() else None
        self._lease_ttl = lease_ttl
        self._now_fn = now_fn

    async def list_runs(
        self,
        *,
        status: ReconciliationRunStatus | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> ReconciliationRunListResponse:
        """Return paginated historical reconciliation runs for admin inspection."""
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total = await repo.list_reconciliation_runs(
                status=status.value if status is not None else None,
                limit=limit,
                offset=offset,
            )
            await uow.commit()
        return ReconciliationRunListResponse(
            items=[_to_run_response(row) for row in rows],
            total=total,
            limit=limit,
            offset=offset,
        )

    async def reconcile_from_outbox_payload(
        self, payload: dict[str, Any] | None = None
    ) -> ReconciliationRunResponse:
        """Handle a RECONCILE_STRIPE outbox job using explicit or default prior-day window."""
        now = self._now_fn()
        default_start, default_end = default_daily_reconciliation_window(now)
        raw_payload = payload or {}
        period_start = _parse_iso_dt(raw_payload.get("period_start")) or default_start
        period_end = _parse_iso_dt(raw_payload.get("period_end")) or default_end
        rerun = bool(raw_payload.get("rerun", False))
        return await self.reconcile_window(
            period_start=period_start,
            period_end=period_end,
            rerun=rerun,
        )

    async def reconcile_window(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
        rerun: bool = False,
    ) -> ReconciliationRunResponse:
        """Reconcile Stripe payments/refunds against PostgreSQL for [period_start, period_end)."""
        if period_start >= period_end:
            raise ValidationDomainError(
                "period_start must be strictly earlier than period_end.",
                code="INVALID_RECONCILIATION_WINDOW",
            )

        started_at = self._now_fn()
        claim_owner = f"reconcile:{uuid4()}"
        lease_expires_at = started_at + self._lease_ttl
        run_id: UUID
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            run, created = await repo.try_claim_reconciliation_run(
                run_id=uuid4(),
                period_start=period_start,
                period_end=period_end,
                started_at=started_at,
                locked_by=claim_owner,
                lease_expires_at=lease_expires_at,
            )
            if not created:
                if (
                    run.status
                    in (
                        ReconciliationRunStatus.MATCHED.value,
                        ReconciliationRunStatus.MISMATCH_FOUND.value,
                    )
                    and not rerun
                ):
                    cached = _to_run_response(run)
                    await uow.commit()
                    return cached

                if run.status == ReconciliationRunStatus.RUNNING.value:
                    lease_active = (
                        run.lease_expires_at is not None and run.lease_expires_at > started_at
                    )
                    if lease_active:
                        conflict_details = [
                            {
                                "run_id": str(run.id),
                                "locked_by": run.locked_by,
                                "lease_expires_at": (
                                    run.lease_expires_at.isoformat()
                                    if run.lease_expires_at is not None
                                    else None
                                ),
                            }
                        ]
                        await uow.rollback()
                        raise ConflictError(
                            "Reconciliation run for this window is already in progress.",
                            code="RECONCILIATION_IN_PROGRESS",
                            details=conflict_details,
                        )

                run.status = ReconciliationRunStatus.RUNNING.value
                run.locked_by = claim_owner
                run.lease_expires_at = lease_expires_at
                run.started_at = started_at
                run.completed_at = None
                run.error_message = None

            run_id = run.id
            await uow.commit()

        try:
            stripe_pis = await self._gateway.list_payment_intents(
                created_gte=period_start,
                created_lt=period_end,
            )
            stripe_refunds = await self._gateway.list_refunds(
                created_gte=period_start,
                created_lt=period_end,
            )
        except Exception as exc:
            await self._record_failed_run(
                run_id=run_id,
                claim_owner=claim_owner,
                error_message=str(exc) or exc.__class__.__name__,
            )
            if isinstance(exc, ExternalServiceUnavailableError):
                raise
            raise ExternalServiceUnavailableError(
                f"Stripe reconciliation interrupted: {exc}",
                code="RECONCILIATION_FAILED",
            ) from exc

        return await self._evaluate_and_persist(
            run_id=run_id,
            claim_owner=claim_owner,
            period_start=period_start,
            period_end=period_end,
            stripe_pis=stripe_pis,
            stripe_refunds=stripe_refunds,
        )

    async def _record_failed_run(
        self,
        *,
        run_id: UUID,
        claim_owner: str,
        error_message: str,
    ) -> None:
        failed_at = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            run = await repo.get_reconciliation_run_by_id(run_id, for_update=True)
            if (
                run is not None
                and run.status == ReconciliationRunStatus.RUNNING.value
                and run.locked_by == claim_owner
            ):
                run.status = ReconciliationRunStatus.FAILED.value
                run.locked_by = None
                run.lease_expires_at = None
                run.completed_at = failed_at
                run.error_message = error_message[:2000]
            await uow.commit()

    async def _evaluate_and_persist(
        self,
        *,
        run_id: UUID,
        claim_owner: str,
        period_start: datetime,
        period_end: datetime,
        stripe_pis: list[StripePaymentIntentSnapshot],
        stripe_refunds: list[StripeRefundSnapshot],
    ) -> ReconciliationRunResponse:
        now = self._now_fn()
        stripe_pi_ids = list({pi.payment_intent_id for pi in stripe_pis})
        stripe_refund_ids = list({ref.stripe_refund_id for ref in stripe_refunds})
        idem_refund_ids = [
            uid
            for uid in (
                _parse_refund_uuid_from_idem_key(ref.idempotency_key_metadata)
                for ref in stripe_refunds
            )
            if uid is not None
        ]

        discrepancies: list[dict[str, Any]] = []
        auto_resolved_ids: list[str] = []

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            run = await repo.get_reconciliation_run_by_id(run_id, for_update=True)
            if run is None:
                raise ExternalServiceUnavailableError(
                    "Reconciliation run record missing during finalization.",
                    code="RECONCILIATION_FAILED",
                )
            if run.status != ReconciliationRunStatus.RUNNING.value or run.locked_by != claim_owner:
                lease_lost_details = [{"run_id": str(run.id), "locked_by": run.locked_by}]
                await uow.rollback()
                raise ConflictError(
                    "Reconciliation run lease was lost before persistence.",
                    code="RECONCILIATION_LEASE_LOST",
                    details=lease_lost_details,
                )

            local_payments = await repo.list_payments_for_reconciliation(
                period_start=period_start,
                period_end=period_end,
                stripe_payment_intent_ids=stripe_pi_ids,
            )
            local_refunds = await repo.list_refunds_for_reconciliation(
                period_start=period_start,
                period_end=period_end,
                stripe_refund_ids=stripe_refund_ids,
                matched_refund_ids=idem_refund_ids,
            )

            # 1. Index & check duplicate Stripe PaymentIntents / order metadata
            stripe_pi_by_id: dict[str, StripePaymentIntentSnapshot] = {}
            pis_by_order_meta: dict[str, list[StripePaymentIntentSnapshot]] = defaultdict(list)
            for pi in stripe_pis:
                if pi.payment_intent_id in stripe_pi_by_id:
                    discrepancies.append(
                        {
                            "type": "DUPLICATE_STRIPE_REFERENCE",
                            "entity_type": "payment_intent",
                            "stripe_payment_intent_id": pi.payment_intent_id,
                            "detail": "Duplicate PaymentIntent ID returned by Stripe list API.",
                        }
                    )
                stripe_pi_by_id[pi.payment_intent_id] = pi
                if pi.order_id_metadata:
                    pis_by_order_meta[pi.order_id_metadata].append(pi)

            for meta_order_id, dup_pis in pis_by_order_meta.items():
                if len(dup_pis) > 1:
                    discrepancies.append(
                        {
                            "type": "DUPLICATE_STRIPE_REFERENCE",
                            "entity_type": "order",
                            "order_id": meta_order_id,
                            "stripe_payment_intent_ids": [p.payment_intent_id for p in dup_pis],
                            "detail": "Multiple Stripe PaymentIntents share the same order_id.",
                        }
                    )

            # 2. Index & check duplicate Stripe Refunds
            stripe_ref_by_id: dict[str, StripeRefundSnapshot] = {}
            stripe_ref_by_idem_uuid: dict[UUID, list[StripeRefundSnapshot]] = defaultdict(list)
            for s_ref in stripe_refunds:
                if s_ref.stripe_refund_id in stripe_ref_by_id:
                    discrepancies.append(
                        {
                            "type": "DUPLICATE_STRIPE_REFERENCE",
                            "entity_type": "refund",
                            "stripe_refund_id": s_ref.stripe_refund_id,
                            "detail": "Duplicate Refund ID returned by Stripe list API.",
                        }
                    )
                stripe_ref_by_id[s_ref.stripe_refund_id] = s_ref
                parsed_uid = _parse_refund_uuid_from_idem_key(s_ref.idempotency_key_metadata)
                if parsed_uid is not None:
                    stripe_ref_by_idem_uuid[parsed_uid].append(s_ref)

            for r_uid, dup_refs in stripe_ref_by_idem_uuid.items():
                if len(dup_refs) > 1:
                    discrepancies.append(
                        {
                            "type": "DUPLICATE_STRIPE_REFERENCE",
                            "entity_type": "refund",
                            "refund_id": str(r_uid),
                            "stripe_refund_ids": [r.stripe_refund_id for r in dup_refs],
                            "detail": (
                                "Multiple Stripe refunds claim the same refund idempotency key."
                            ),
                        }
                    )

            # 3. Compare payments (Stripe <-> Local)
            local_pmt_by_pi = {
                pmt.stripe_payment_intent_id: (pmt, num, oid) for pmt, num, oid in local_payments
            }
            for pi_id, s_pi in stripe_pi_by_id.items():
                pi_status = s_pi.status.strip().lower()
                if pi_id not in local_pmt_by_pi:
                    if pi_status in ("succeeded", "processing", "requires_capture"):
                        stripe_amt = from_stripe_cents(
                            s_pi.amount_received_cents or s_pi.amount_cents
                        )
                        discrepancies.append(
                            {
                                "type": "MISSING_LOCAL_PAYMENT",
                                "entity_type": "payment",
                                "stripe_payment_intent_id": pi_id,
                                "order_id": s_pi.order_id_metadata,
                                "stripe_status": s_pi.status,
                                "amount_eur": f"{stripe_amt:.2f}",
                                "currency": s_pi.currency,
                            }
                        )
                    continue

                pmt, order_num, oid = local_pmt_by_pi[pi_id]
                if s_pi.currency.upper() != pmt.currency.upper():
                    discrepancies.append(
                        {
                            "type": "PAYMENT_CURRENCY_MISMATCH",
                            "entity_type": "payment",
                            "payment_id": str(pmt.id),
                            "order_id": str(oid),
                            "order_number": order_num,
                            "stripe_payment_intent_id": pi_id,
                            "expected_currency": pmt.currency,
                            "stripe_currency": s_pi.currency,
                        }
                    )

                stripe_cents = (
                    s_pi.amount_received_cents
                    if pi_status == "succeeded" and s_pi.amount_received_cents is not None
                    else s_pi.amount_cents
                )
                if pi_status == "succeeded" and pmt.status in _SETTLED_PAYMENT_STATUSES:
                    expected_cents = to_stripe_cents(pmt.amount_captured)
                    if stripe_cents != expected_cents:
                        discrepancies.append(
                            {
                                "type": "PAYMENT_AMOUNT_MISMATCH",
                                "entity_type": "payment",
                                "payment_id": str(pmt.id),
                                "order_id": str(oid),
                                "order_number": order_num,
                                "stripe_payment_intent_id": pi_id,
                                "ledger_eur": f"{pmt.amount_captured:.2f}",
                                "stripe_eur": f"{from_stripe_cents(stripe_cents):.2f}",
                            }
                        )
                elif (pi_status == "succeeded" and pmt.status not in _SETTLED_PAYMENT_STATUSES) or (
                    pi_status in ("canceled", "requires_payment_method")
                    and pmt.status in _SETTLED_PAYMENT_STATUSES
                ):
                    discrepancies.append(
                        {
                            "type": "PAYMENT_STATUS_MISMATCH",
                            "entity_type": "payment",
                            "payment_id": str(pmt.id),
                            "order_id": str(oid),
                            "order_number": order_num,
                            "stripe_payment_intent_id": pi_id,
                            "ledger_status": pmt.status,
                            "stripe_status": s_pi.status,
                        }
                    )

            for pmt, order_num, oid in local_payments:
                if (
                    pmt.stripe_payment_intent_id not in stripe_pi_by_id
                    and pmt.status in _SETTLED_PAYMENT_STATUSES
                ):
                    discrepancies.append(
                        {
                            "type": "MISSING_STRIPE_PAYMENT",
                            "entity_type": "payment",
                            "payment_id": str(pmt.id),
                            "order_id": str(oid),
                            "order_number": order_num,
                            "stripe_payment_intent_id": pmt.stripe_payment_intent_id,
                            "ledger_eur": f"{pmt.amount_captured:.2f}",
                        }
                    )

            # 4. Compare refunds & safely auto-resolve confirmed PENDING refunds
            matched_stripe_refund_ids: set[str] = set()
            orders_needing_recompute: dict[UUID, RefundModel] = {}

            for local_ref, local_pi_id in local_refunds:
                matched_s_ref: StripeRefundSnapshot | None = None
                if local_ref.stripe_refund_id and local_ref.stripe_refund_id in stripe_ref_by_id:
                    matched_s_ref = stripe_ref_by_id[local_ref.stripe_refund_id]
                else:
                    idem_matches = stripe_ref_by_idem_uuid.get(local_ref.id, [])
                    if len(idem_matches) == 1:
                        matched_s_ref = idem_matches[0]

                if matched_s_ref is None:
                    if local_ref.status == RefundStatus.SUCCEEDED.value:
                        discrepancies.append(
                            {
                                "type": "MISSING_STRIPE_REFUND",
                                "entity_type": "refund",
                                "refund_id": str(local_ref.id),
                                "order_id": str(local_ref.order_id),
                                "stripe_refund_id": local_ref.stripe_refund_id,
                                "ledger_eur": f"{local_ref.amount:.2f}",
                            }
                        )
                    elif local_ref.status == RefundStatus.PENDING.value:
                        discrepancies.append(
                            {
                                "type": "REFUND_PENDING_UNMATCHED",
                                "entity_type": "refund",
                                "refund_id": str(local_ref.id),
                                "order_id": str(local_ref.order_id),
                                "ledger_eur": f"{local_ref.amount:.2f}",
                            }
                        )
                    continue

                matched_stripe_refund_ids.add(matched_s_ref.stripe_refund_id)
                s_ref_status = matched_s_ref.status.strip().lower()
                expected_cents = to_stripe_cents(local_ref.amount)

                if matched_s_ref.currency.upper() != "EUR":
                    discrepancies.append(
                        {
                            "type": "REFUND_CURRENCY_MISMATCH",
                            "entity_type": "refund",
                            "refund_id": str(local_ref.id),
                            "stripe_refund_id": matched_s_ref.stripe_refund_id,
                            "expected_currency": "EUR",
                            "stripe_currency": matched_s_ref.currency,
                        }
                    )
                    continue

                if matched_s_ref.amount_cents != expected_cents:
                    discrepancies.append(
                        {
                            "type": "REFUND_AMOUNT_MISMATCH",
                            "entity_type": "refund",
                            "refund_id": str(local_ref.id),
                            "stripe_refund_id": matched_s_ref.stripe_refund_id,
                            "ledger_eur": f"{local_ref.amount:.2f}",
                            "stripe_eur": f"{from_stripe_cents(matched_s_ref.amount_cents):.2f}",
                        }
                    )
                    continue

                if (
                    matched_s_ref.payment_intent_id
                    and matched_s_ref.payment_intent_id != local_pi_id
                ):
                    discrepancies.append(
                        {
                            "type": "REFUND_PAYMENT_MISMATCH",
                            "entity_type": "refund",
                            "refund_id": str(local_ref.id),
                            "stripe_refund_id": matched_s_ref.stripe_refund_id,
                            "expected_pi": local_pi_id,
                            "stripe_pi": matched_s_ref.payment_intent_id,
                        }
                    )
                    continue

                if local_ref.status == RefundStatus.PENDING.value and s_ref_status == "succeeded":
                    # Quarantined records must never be auto-resolved
                    if local_ref.locked_by is not None and local_ref.locked_by.startswith(
                        "quarantine:"
                    ):
                        discrepancies.append(
                            {
                                "type": "REFUND_QUARANTINED",
                                "entity_type": "refund",
                                "refund_id": str(local_ref.id),
                                "stripe_refund_id": matched_s_ref.stripe_refund_id,
                                "locked_by": local_ref.locked_by,
                            }
                        )
                        continue
                    # Safe auto-resolution iff lease is expired/unowned & match is verified
                    if _is_refund_lease_free(local_ref, now):
                        finalized = await self._safely_finalize_pending_refund(
                            repo,
                            order_id=local_ref.order_id,
                            refund_id=local_ref.id,
                            stripe_refund_id=matched_s_ref.stripe_refund_id,
                            now=now,
                        )
                        if finalized:
                            orders_needing_recompute[local_ref.order_id] = local_ref
                            auto_resolved_ids.append(str(local_ref.id))
                            local_ref.status = RefundStatus.SUCCEEDED.value
                            local_ref.stripe_refund_id = matched_s_ref.stripe_refund_id
                        elif local_ref.status == RefundStatus.PENDING.value:
                            discrepancies.append(
                                {
                                    "type": "REFUND_PENDING_ACTIVE_LEASE",
                                    "entity_type": "refund",
                                    "refund_id": str(local_ref.id),
                                    "stripe_refund_id": matched_s_ref.stripe_refund_id,
                                }
                            )
                        elif local_ref.status != RefundStatus.SUCCEEDED.value:
                            discrepancies.append(
                                {
                                    "type": "REFUND_STATUS_MISMATCH",
                                    "entity_type": "refund",
                                    "refund_id": str(local_ref.id),
                                    "order_id": str(local_ref.order_id),
                                    "stripe_refund_id": matched_s_ref.stripe_refund_id,
                                    "ledger_status": local_ref.status,
                                    "stripe_status": matched_s_ref.status,
                                }
                            )
                    else:
                        discrepancies.append(
                            {
                                "type": "REFUND_PENDING_ACTIVE_LEASE",
                                "entity_type": "refund",
                                "refund_id": str(local_ref.id),
                                "stripe_refund_id": matched_s_ref.stripe_refund_id,
                            }
                        )
                elif local_ref.status != (
                    RefundStatus.SUCCEEDED.value
                    if s_ref_status == "succeeded"
                    else (
                        RefundStatus.PENDING.value
                        if s_ref_status == "pending"
                        else RefundStatus.FAILED.value
                    )
                ):
                    discrepancies.append(
                        {
                            "type": "REFUND_STATUS_MISMATCH",
                            "entity_type": "refund",
                            "refund_id": str(local_ref.id),
                            "order_id": str(local_ref.order_id),
                            "stripe_refund_id": matched_s_ref.stripe_refund_id,
                            "ledger_status": local_ref.status,
                            "stripe_status": matched_s_ref.status,
                        }
                    )

            # Re-fetch local payments/refunds after any safe auto-resolutions for accurate totals
            for s_ref in stripe_refunds:
                if (
                    s_ref.stripe_refund_id not in matched_stripe_refund_ids
                    and s_ref.status.strip().lower() == "succeeded"
                ):
                    discrepancies.append(
                        {
                            "type": "MISSING_LOCAL_REFUND",
                            "entity_type": "refund",
                            "stripe_refund_id": s_ref.stripe_refund_id,
                            "stripe_payment_intent_id": s_ref.payment_intent_id,
                            "amount_eur": f"{from_stripe_cents(s_ref.amount_cents):.2f}",
                            "currency": s_ref.currency,
                        }
                    )

            # 5. Partial refund cumulative consistency check per payment
            stripe_refund_sum_by_pi: dict[str, Decimal] = defaultdict(lambda: ZERO_EUR)
            for s_ref in stripe_refunds:
                if (
                    s_ref.payment_intent_id
                    and s_ref.status.strip().lower() == "succeeded"
                    and s_ref.currency.upper() == "EUR"
                ):
                    stripe_refund_sum_by_pi[s_ref.payment_intent_id] = quantize_eur(
                        stripe_refund_sum_by_pi[s_ref.payment_intent_id]
                        + from_stripe_cents(s_ref.amount_cents)
                    )

            for pmt, order_num, oid in local_payments:
                if pmt.stripe_payment_intent_id in stripe_refund_sum_by_pi:
                    expected_refunded = stripe_refund_sum_by_pi[pmt.stripe_payment_intent_id]
                    if quantize_eur(pmt.amount_refunded) < expected_refunded:
                        # Only flag if not already explained by MISSING_LOCAL_REFUND on that PI
                        has_missing_local = any(
                            d.get("type") == "MISSING_LOCAL_REFUND"
                            and d.get("stripe_payment_intent_id") == pmt.stripe_payment_intent_id
                            for d in discrepancies
                        )
                        if not has_missing_local:
                            discrepancies.append(
                                {
                                    "type": "PARTIAL_REFUND_TOTAL_MISMATCH",
                                    "entity_type": "payment",
                                    "payment_id": str(pmt.id),
                                    "order_id": str(oid),
                                    "order_number": order_num,
                                    "ledger_refunded_eur": f"{pmt.amount_refunded:.2f}",
                                    "stripe_refunded_eur": f"{expected_refunded:.2f}",
                                }
                            )

            # 6. Compute net EUR totals
            stripe_gross_eur = quantize_eur(
                sum(
                    (
                        from_stripe_cents(
                            pi.amount_received_cents
                            if pi.amount_received_cents is not None
                            else pi.amount_cents
                        )
                        for pi in stripe_pi_by_id.values()
                        if pi.status.strip().lower() == "succeeded" and pi.currency.upper() == "EUR"
                    ),
                    start=ZERO_EUR,
                )
            )
            stripe_refunded_eur = quantize_eur(
                sum(
                    (
                        from_stripe_cents(ref.amount_cents)
                        for ref in stripe_ref_by_id.values()
                        if ref.status.strip().lower() == "succeeded"
                        and ref.currency.upper() == "EUR"
                    ),
                    start=ZERO_EUR,
                )
            )
            stripe_net_eur = quantize_eur(stripe_gross_eur - stripe_refunded_eur)

            ledger_gross_eur = quantize_eur(
                sum(
                    (
                        pmt.amount_captured
                        for pmt, _num, _oid in local_payments
                        if pmt.status in _SETTLED_PAYMENT_STATUSES
                    ),
                    start=ZERO_EUR,
                )
            )
            ledger_refunded_eur = quantize_eur(
                sum(
                    (
                        ref.amount
                        for ref, _pi in local_refunds
                        if ref.status == RefundStatus.SUCCEEDED.value
                    ),
                    start=ZERO_EUR,
                )
            )
            ledger_net_eur = quantize_eur(ledger_gross_eur - ledger_refunded_eur)

            if stripe_net_eur != ledger_net_eur and not discrepancies:
                discrepancies.append(
                    {
                        "type": "NET_TOTAL_MISMATCH",
                        "entity_type": "reconciliation_run",
                        "stripe_net_eur": f"{stripe_net_eur:.2f}",
                        "ledger_net_eur": f"{ledger_net_eur:.2f}",
                    }
                )

            final_status = (
                ReconciliationRunStatus.MATCHED.value
                if not discrepancies
                else ReconciliationRunStatus.MISMATCH_FOUND.value
            )
            summary: dict[str, Any] = {
                "stripe_payment_count": len(stripe_pi_by_id),
                "local_payment_count": len(local_payments),
                "stripe_refund_count": len(stripe_ref_by_id),
                "local_refund_count": len(local_refunds),
                "stripe_gross_eur": f"{stripe_gross_eur:.2f}",
                "stripe_refunded_eur": f"{stripe_refunded_eur:.2f}",
                "ledger_gross_eur": f"{ledger_gross_eur:.2f}",
                "ledger_refunded_eur": f"{ledger_refunded_eur:.2f}",
                "auto_resolved_count": len(auto_resolved_ids),
                "auto_resolved_refund_ids": auto_resolved_ids,
            }

            run.stripe_net_eur = stripe_net_eur
            run.ledger_net_eur = ledger_net_eur
            run.discrepancy_count = len(discrepancies)
            run.discrepancies_json = discrepancies
            run.summary_json = summary
            run.status = final_status
            run.locked_by = None
            run.lease_expires_at = None
            run.completed_at = now
            run.error_message = None

            if final_status == ReconciliationRunStatus.MISMATCH_FOUND.value:
                logger.warning(
                    "reconciliation.mismatch_found",
                    extra={
                        "run_id": str(run.id),
                        "discrepancy_count": len(discrepancies),
                        "stripe_net_eur": f"{stripe_net_eur:.2f}",
                        "ledger_net_eur": f"{ledger_net_eur:.2f}",
                    },
                )
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=None,
                        actor_role=None,
                        action="STRIPE_RECONCILIATION_MISMATCH",
                        entity_type="reconciliation_run",
                        entity_id=run.id,
                        before_state=None,
                        after_state={
                            "period_start": period_start.isoformat(),
                            "period_end": period_end.isoformat(),
                            "discrepancy_count": len(discrepancies),
                            "stripe_net_eur": f"{stripe_net_eur:.2f}",
                            "ledger_net_eur": f"{ledger_net_eur:.2f}",
                        },
                        created_at=now,
                    )
                )
                if self._alert_email is not None:
                    await repo.enqueue_outbox_job_idempotent(
                        OutboxJobModel(
                            id=uuid4(),
                            job_type="SEND_EMAIL",
                            dedupe_key=f"reconcile_mismatch:{run.id}",
                            payload={
                                "event": "RECONCILIATION_MISMATCH_ALERT",
                                "to_email": self._alert_email,
                                "run_id": str(run.id),
                                "period_start": period_start.isoformat(),
                                "period_end": period_end.isoformat(),
                                "discrepancy_count": len(discrepancies),
                                "stripe_net_eur": f"{stripe_net_eur:.2f}",
                                "ledger_net_eur": f"{ledger_net_eur:.2f}",
                            },
                            next_retry_at=now,
                            status="PENDING",
                            attempts=0,
                            max_attempts=5,
                            created_at=now,
                        )
                    )

            response = _to_run_response(run)
            await uow.commit()
            return response

    async def _safely_finalize_pending_refund(
        self,
        repo: ReconciliationRepository,
        *,
        order_id: UUID,
        refund_id: UUID,
        stripe_refund_id: str,
        now: datetime,
    ) -> bool:
        order = await repo.get_order_by_id(order_id, for_update=True)
        payment = await repo.get_payment_by_order_id(order_id, for_update=True)
        refunds = await repo.list_refunds_for_order(order_id, for_update=True)
        target = next((r for r in refunds if r.id == refund_id), None)
        locked_now = max(now, self._now_fn())
        if (
            target is None
            or target.status != RefundStatus.PENDING.value
            or not _is_refund_lease_free(target, locked_now)
        ):
            return False
        target.stripe_refund_id = stripe_refund_id
        target.status = RefundStatus.SUCCEEDED.value
        target.locked_by = None
        target.lease_expires_at = None
        if payment is not None:
            recompute_payment_refund_totals(payment, refunds, now=locked_now)
        if order is not None:
            tx_session = getattr(repo, "_session", None)
            if isinstance(tx_session, AsyncSession):
                from app.modules.loyalty.service import reverse_earned_points_on_refund_in_tx

                await reverse_earned_points_on_refund_in_tx(
                    tx_session,
                    order=order,
                    refund=target,
                    now=locked_now,
                )
            await repo.add_order_status_history(
                OrderStatusHistoryModel(
                    id=uuid4(),
                    order_id=order.id,
                    from_status=order.status,
                    to_status=order.status,
                    changed_by_user_id=None,
                    reason=(
                        f"Reconciled confirmed Stripe refund {stripe_refund_id} "
                        f"({target.amount:.2f} EUR)."
                    ),
                    created_at=locked_now,
                )
            )
            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=None,
                    actor_role=None,
                    action="RECONCILE_SAFE_PENDING_REFUND_FINALIZED",
                    entity_type="order",
                    entity_id=order.id,
                    before_state={"refund_status": RefundStatus.PENDING.value},
                    after_state={
                        "refund_id": str(target.id),
                        "stripe_refund_id": stripe_refund_id,
                        "amount": f"{target.amount:.2f}",
                    },
                    created_at=locked_now,
                )
            )
            if target.reason not in (
                "EXPIRY_RACE_AUTO_REFUND",
                "ORDER_CANCELLED",
                "PICKING_ADJUSTMENT",
            ):
                await repo.enqueue_outbox_job_idempotent(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=f"manual_refund:{target.id}",
                        payload={
                            "event": "ORDER_MANUAL_REFUND",
                            "order_id": str(order.id),
                            "order_number": order.order_number,
                            "customer_id": str(order.customer_id),
                            "refund_amount": f"{target.amount:.2f}",
                            "stripe_refund_id": stripe_refund_id,
                            "reason": target.reason,
                        },
                        next_retry_at=locked_now,
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        created_at=locked_now,
                    )
                )
        return True
