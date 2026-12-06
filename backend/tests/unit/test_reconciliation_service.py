import asyncio
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from app.core.exceptions import (
    ConflictError,
    ExternalServiceUnavailableError,
    ValidationDomainError,
)
from app.modules.checkout.gateway import (
    StripeHttpPaymentGateway,
    StripePaymentIntentSnapshot,
    StripeRefundSnapshot,
)
from app.modules.orders.models import OrderModel, OrderStatus
from app.modules.payments.models import (
    PaymentModel,
    PaymentStatus,
    ReconciliationRunModel,
    ReconciliationRunStatus,
    RefundModel,
    RefundStatus,
)
from app.modules.payments.reconciliation_service import StripeReconciliationService

from tests.unit.test_checkout_service import _seed_checkout_world
from tests.unit.test_orders_service import (
    _MemoryOrdersRepo,
    _OrdersMemoryState,
    _OrdersSnapshotUoW,
    _seed_confirmed_order,
)


class _ReconcileMemoryState(_OrdersMemoryState):
    def __init__(self, now: datetime) -> None:
        super().__init__(now)
        self.reconciliation_runs: dict[tuple[datetime, datetime], ReconciliationRunModel] = {}


class _ReconcileSnapshotUoW(_OrdersSnapshotUoW):
    def __init__(self, state: _ReconcileMemoryState) -> None:
        super().__init__(state)
        self._rec_state = state
        self._rec_snapshot = deepcopy(state.reconciliation_runs)

    async def __aenter__(self) -> "_ReconcileSnapshotUoW":
        return self

    async def rollback(self) -> None:
        await super().rollback()
        self._rec_state.reconciliation_runs = self._rec_snapshot


class _MemoryReconciliationRepo(_MemoryOrdersRepo):
    def __init__(
        self,
        state: _ReconcileMemoryState,
        *,
        on_lock_order: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(state)
        self._rec_state = state
        self._on_lock_order = on_lock_order

    async def get_order_by_id(
        self, order_id: UUID, *, for_update: bool = False
    ) -> OrderModel | None:
        if for_update and self._on_lock_order is not None:
            self._on_lock_order()
        return await super().get_order_by_id(order_id, for_update=for_update)

    async def try_claim_reconciliation_run(
        self,
        *,
        run_id: UUID,
        period_start: datetime,
        period_end: datetime,
        started_at: datetime,
        locked_by: str,
        lease_expires_at: datetime,
    ) -> tuple[ReconciliationRunModel, bool]:
        key = (period_start, period_end)
        existing = self._rec_state.reconciliation_runs.get(key)
        if existing is None:
            existing = ReconciliationRunModel(
                id=run_id,
                period_start=period_start,
                period_end=period_end,
                stripe_net_eur=Decimal("0.00"),
                ledger_net_eur=Decimal("0.00"),
                discrepancy_count=0,
                discrepancies_json=[],
                summary_json={},
                status=ReconciliationRunStatus.RUNNING.value,
                locked_by=locked_by,
                lease_expires_at=lease_expires_at,
                started_at=started_at,
                completed_at=None,
                error_message=None,
                created_at=started_at,
            )
            self._rec_state.reconciliation_runs[key] = existing
            return existing, True
        return existing, False

    async def get_reconciliation_run_by_id(
        self, run_id: UUID, *, for_update: bool = False
    ) -> ReconciliationRunModel | None:
        _ = for_update
        return next(
            (r for r in self._rec_state.reconciliation_runs.values() if r.id == run_id),
            None,
        )

    async def list_reconciliation_runs(
        self,
        *,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ReconciliationRunModel], int]:
        rows = list(self._rec_state.reconciliation_runs.values())
        if status is not None:
            rows = [r for r in rows if r.status == status]
        rows.sort(key=lambda r: (r.period_start, r.created_at, r.id), reverse=True)
        return rows[offset : offset + limit], len(rows)

    async def list_payments_for_reconciliation(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
        stripe_payment_intent_ids: list[str],
    ) -> list[tuple[PaymentModel, str, UUID]]:
        wanted_pis = set(stripe_payment_intent_ids)
        result: list[tuple[PaymentModel, str, UUID]] = []
        for pmt in self._rec_state.payments.values():
            order = self._rec_state.orders.get(pmt.order_id)
            if (
                period_start <= pmt.created_at < period_end
                or pmt.stripe_payment_intent_id in wanted_pis
            ):
                result.append((pmt, order.order_number if order else "UNKNOWN", pmt.order_id))
        return result

    async def list_refunds_for_reconciliation(
        self,
        *,
        period_start: datetime,
        period_end: datetime,
        stripe_refund_ids: list[str],
        matched_refund_ids: list[UUID],
    ) -> list[tuple[RefundModel, str]]:
        wanted_sids = set(stripe_refund_ids)
        wanted_ids = set(matched_refund_ids)
        pi_by_payment = {
            pmt.id: pmt.stripe_payment_intent_id for pmt in self._rec_state.payments.values()
        }
        result: list[tuple[RefundModel, str]] = []
        for ref in self._rec_state.refunds:
            if (
                period_start <= ref.created_at < period_end
                or (ref.stripe_refund_id is not None and ref.stripe_refund_id in wanted_sids)
                or ref.id in wanted_ids
            ):
                result.append((ref, pi_by_payment.get(ref.payment_id, "")))
        return result


class _FakeReconcileStripeGateway:
    def __init__(self) -> None:
        self.payment_intents: list[StripePaymentIntentSnapshot] = []
        self.refunds: list[StripeRefundSnapshot] = []
        self.fail_fetch = False
        self.fetch_calls = 0

    async def list_payment_intents(
        self, *, created_gte: datetime, created_lt: datetime
    ) -> list[StripePaymentIntentSnapshot]:
        _ = (created_gte, created_lt)
        self.fetch_calls += 1
        if self.fail_fetch:
            raise ExternalServiceUnavailableError(
                "Stripe list timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        return list(self.payment_intents)

    async def list_refunds(
        self, *, created_gte: datetime, created_lt: datetime
    ) -> list[StripeRefundSnapshot]:
        _ = (created_gte, created_lt)
        if self.fail_fetch:
            raise ExternalServiceUnavailableError(
                "Stripe refunds timeout", code="PAYMENT_STATUS_UNCERTAIN"
            )
        return list(self.refunds)


def _seed_order_payment(
    state: _ReconcileMemoryState,
    *,
    amount_eur: Decimal = Decimal("40.00"),
    payment_status: PaymentStatus = PaymentStatus.SUCCEEDED,
    pi_id: str | None = None,
) -> tuple[UUID, PaymentModel]:
    _user_id, _addr, deliv_slot_id, _coll, prod_a, prod_b = _seed_checkout_world(state)
    profile_id = next(iter(state.profiles.values())).id
    order_id, _, _ = _seed_confirmed_order(
        state,
        customer_profile_id=profile_id,
        slot_id=deliv_slot_id,
        product_a_id=prod_a,
        product_b_id=prod_b,
    )
    pmt = state.payments[order_id]
    if pi_id is not None:
        pmt.stripe_payment_intent_id = pi_id
    pmt.amount_authorized = amount_eur
    pmt.amount_captured = (
        amount_eur if payment_status != PaymentStatus.REQUIRES_PAYMENT else Decimal("0.00")
    )
    pmt.status = payment_status.value
    pmt.created_at = state.now
    state.orders[order_id].total_amount = amount_eur
    state.orders[order_id].status = OrderStatus.CONFIRMED.value
    return order_id, pmt


@pytest.mark.unit
async def test_reconcile_matched_partial_refunds_and_idempotent_rerun() -> None:
    now = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    window_start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    window_end = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    state = _ReconcileMemoryState(window_start + timedelta(hours=12))
    order_id, pmt = _seed_order_payment(state, amount_eur=Decimal("50.00"), pi_id="pi_match_1")
    pmt.amount_refunded = Decimal("12.50")
    pmt.status = PaymentStatus.PARTIALLY_REFUNDED.value

    ref_id = uuid4()
    state.refunds.append(
        RefundModel(
            id=ref_id,
            payment_id=pmt.id,
            order_id=order_id,
            stripe_refund_id="re_partial_1",
            amount=Decimal("12.50"),
            reason="Partial refund",
            status=RefundStatus.SUCCEEDED.value,
            created_at=window_start + timedelta(hours=14),
        )
    )

    gw = _FakeReconcileStripeGateway()
    gw.payment_intents.append(
        StripePaymentIntentSnapshot(
            payment_intent_id="pi_match_1",
            status="succeeded",
            amount_cents=5000,
            currency="EUR",
            order_id_metadata=str(order_id),
            amount_received_cents=5000,
            created_at=window_start + timedelta(hours=12),
        )
    )
    gw.refunds.append(
        StripeRefundSnapshot(
            stripe_refund_id="re_partial_1",
            payment_intent_id="pi_match_1",
            status="succeeded",
            amount_cents=1250,
            currency="EUR",
            created_at=window_start + timedelta(hours=14),
            idempotency_key_metadata=f"refund_{ref_id}",
        )
    )

    state.now = now
    svc = StripeReconciliationService(
        uow_factory=lambda: _ReconcileSnapshotUoW(state),
        gateway=gw,
        repo_factory=lambda _s: _MemoryReconciliationRepo(state),
        now_fn=lambda: state.now,
    )

    run1 = await svc.reconcile_window(period_start=window_start, period_end=window_end)
    assert run1.status == ReconciliationRunStatus.MATCHED
    assert run1.discrepancy_count == 0
    assert run1.stripe_net_eur == Decimal("37.50")
    assert run1.ledger_net_eur == Decimal("37.50")
    assert run1.discrepancies == []
    assert gw.fetch_calls == 1

    # Idempotent replay returns cached run without re-calling Stripe or duplicating row
    run_replay = await svc.reconcile_window(period_start=window_start, period_end=window_end)
    assert run_replay.id == run1.id
    assert gw.fetch_calls == 1
    assert len(state.reconciliation_runs) == 1

    # Explicit rerun refreshes existing row cleanly in-place
    run_forced = await svc.reconcile_window(
        period_start=window_start, period_end=window_end, rerun=True
    )
    assert run_forced.id == run1.id
    assert gw.fetch_calls == 2
    assert len(state.reconciliation_runs) == 1


@pytest.mark.unit
async def test_reconcile_detects_missing_mismatches_duplicates_and_safe_pending_resolution() -> (
    None
):
    window_start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    window_end = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    state = _ReconcileMemoryState(window_start + timedelta(hours=8))

    # 1. Local payment missing on Stripe
    _ord_missing_stripe, _ = _seed_order_payment(
        state, amount_eur=Decimal("20.00"), pi_id="pi_local_only"
    )
    # 2. Payment with amount + currency mismatch on Stripe
    ord_mismatch, _ = _seed_order_payment(
        state, amount_eur=Decimal("30.00"), pi_id="pi_amt_curr_bad"
    )
    # 3. Safe pending refund auto-resolved + local SUCCEEDED refund whose Stripe status is pending
    ord_ref, pmt_ref = _seed_order_payment(state, amount_eur=Decimal("40.00"), pi_id="pi_ref_ok")
    safe_pending_id = uuid4()
    local_succ_stripe_pend_id = uuid4()
    state.refunds.append(
        RefundModel(
            id=safe_pending_id,
            payment_id=pmt_ref.id,
            order_id=ord_ref,
            stripe_refund_id=None,
            amount=Decimal("10.00"),
            reason="Crashed DB commit after Stripe succeeded",
            status=RefundStatus.PENDING.value,
            locked_by="dead-pod",
            lease_expires_at=window_start + timedelta(hours=9),  # Expired lease
            created_at=window_start + timedelta(hours=8),
        )
    )
    state.refunds.append(
        RefundModel(
            id=local_succ_stripe_pend_id,
            payment_id=pmt_ref.id,
            order_id=ord_ref,
            stripe_refund_id="re_still_pending_on_stripe",
            amount=Decimal("5.00"),
            reason="Prematurely marked succeeded?",
            status=RefundStatus.SUCCEEDED.value,
            created_at=window_start + timedelta(hours=8, minutes=30),
        )
    )
    pmt_ref.amount_refunded = Decimal("5.00")
    pmt_ref.status = PaymentStatus.PARTIALLY_REFUNDED.value

    gw = _FakeReconcileStripeGateway()
    orphan_order_id = uuid4()
    dup_order_id = uuid4()
    gw.payment_intents.extend(
        [
            # Amount & currency mismatch vs pi_amt_curr_bad (30.00 EUR vs 29.00 USD)
            StripePaymentIntentSnapshot(
                payment_intent_id="pi_amt_curr_bad",
                status="succeeded",
                amount_cents=2900,
                currency="USD",
                order_id_metadata=str(ord_mismatch),
                amount_received_cents=2900,
            ),
            # Valid PI for ord_ref
            StripePaymentIntentSnapshot(
                payment_intent_id="pi_ref_ok",
                status="succeeded",
                amount_cents=4000,
                currency="EUR",
                order_id_metadata=str(ord_ref),
                amount_received_cents=4000,
            ),
            # Missing locally
            StripePaymentIntentSnapshot(
                payment_intent_id="pi_stripe_only",
                status="succeeded",
                amount_cents=1500,
                currency="EUR",
                order_id_metadata=str(orphan_order_id),
                amount_received_cents=1500,
            ),
            # Duplicate Stripe PIs referencing same order_id metadata
            StripePaymentIntentSnapshot(
                payment_intent_id="pi_dup_1",
                status="succeeded",
                amount_cents=1000,
                currency="EUR",
                order_id_metadata=str(dup_order_id),
                amount_received_cents=1000,
            ),
            StripePaymentIntentSnapshot(
                payment_intent_id="pi_dup_2",
                status="succeeded",
                amount_cents=1000,
                currency="EUR",
                order_id_metadata=str(dup_order_id),
                amount_received_cents=1000,
            ),
        ]
    )
    gw.refunds.extend(
        [
            # Matches safe_pending_id deterministically via PI + idempotency key + EUR + amount
            StripeRefundSnapshot(
                stripe_refund_id="re_safe_resolved",
                payment_intent_id="pi_ref_ok",
                status="succeeded",
                amount_cents=1000,
                currency="EUR",
                idempotency_key_metadata=f"refund_{safe_pending_id}",
            ),
            # Local SUCCEEDED refund vs Stripe pending -> REFUND_STATUS_MISMATCH
            StripeRefundSnapshot(
                stripe_refund_id="re_still_pending_on_stripe",
                payment_intent_id="pi_ref_ok",
                status="pending",
                amount_cents=500,
                currency="EUR",
            ),
            # Manual Stripe dashboard refund missing locally
            StripeRefundSnapshot(
                stripe_refund_id="re_manual_dashboard",
                payment_intent_id="pi_ref_ok",
                status="succeeded",
                amount_cents=250,
                currency="EUR",
            ),
        ]
    )

    state.now = window_end + timedelta(hours=1)
    svc = StripeReconciliationService(
        uow_factory=lambda: _ReconcileSnapshotUoW(state),
        gateway=gw,
        repo_factory=lambda _s: _MemoryReconciliationRepo(state),
        now_fn=lambda: state.now,
    )

    run = await svc.reconcile_window(period_start=window_start, period_end=window_end)
    assert run.status == ReconciliationRunStatus.MISMATCH_FOUND
    types = {item["type"] for item in run.discrepancies}
    assert {
        "MISSING_STRIPE_PAYMENT",
        "MISSING_LOCAL_PAYMENT",
        "PAYMENT_AMOUNT_MISMATCH",
        "PAYMENT_CURRENCY_MISMATCH",
        "DUPLICATE_STRIPE_REFERENCE",
        "REFUND_STATUS_MISMATCH",
        "MISSING_LOCAL_REFUND",
    }.issubset(types)

    # Safe pending refund finalized atomically; unsafe cases untouched
    resolved_ref = next(r for r in state.refunds if r.id == safe_pending_id)
    assert resolved_ref.status == RefundStatus.SUCCEEDED.value
    assert resolved_ref.stripe_refund_id == "re_safe_resolved"
    assert state.payments[ord_ref].amount_refunded == Decimal("15.00")
    assert run.summary["auto_resolved_count"] == 1
    assert any(a.action == "RECONCILE_SAFE_PENDING_REFUND_FINALIZED" for a in state.audit_logs)
    # Local missing payment was flagged, NOT fabricated
    assert len(state.payments) == 3
    assert any(a.action == "STRIPE_RECONCILIATION_MISMATCH" for a in state.audit_logs)


@pytest.mark.unit
async def test_reconcile_interrupted_failure_records_failed_run_and_recovers_on_rerun() -> None:
    window_start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    window_end = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    state = _ReconcileMemoryState(window_start + timedelta(hours=6))
    gw = _FakeReconcileStripeGateway()
    gw.fail_fetch = True

    svc = StripeReconciliationService(
        uow_factory=lambda: _ReconcileSnapshotUoW(state),
        gateway=gw,
        repo_factory=lambda _s: _MemoryReconciliationRepo(state),
        now_fn=lambda: state.now,
    )

    with pytest.raises(ExternalServiceUnavailableError):
        await svc.reconcile_window(period_start=window_start, period_end=window_end)

    failed_run = next(iter(state.reconciliation_runs.values()))
    assert failed_run.status == ReconciliationRunStatus.FAILED.value
    assert failed_run.error_message is not None and "timeout" in failed_run.error_message.lower()

    # Subsequent retry after Stripe recovers updates the same window cleanly to MATCHED
    gw.fail_fetch = False
    state.now = window_end + timedelta(minutes=5)
    recovered = await svc.reconcile_window(period_start=window_start, period_end=window_end)
    assert recovered.id == failed_run.id
    assert recovered.status == ReconciliationRunStatus.MATCHED
    assert recovered.error_message is None
    assert len(state.reconciliation_runs) == 1

    with pytest.raises(ValidationDomainError):
        await svc.reconcile_window(period_start=window_end, period_end=window_start)


@pytest.mark.unit
async def test_stripe_http_gateway_paginates_payment_intents_and_refunds() -> None:
    requests_seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(str(request.url))
        if request.url.path == "/v1/payment_intents":
            if "starting_after=pi_1" in str(request.url):
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "id": "pi_2",
                                "status": "succeeded",
                                "amount": 2500,
                                "amount_received": 2500,
                                "currency": "eur",
                                "created": 1764760000,
                                "metadata": {},
                            }
                        ],
                        "has_more": False,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "pi_1",
                            "status": "succeeded",
                            "amount": 1500,
                            "amount_received": 1500,
                            "currency": "eur",
                            "created": 1764750000,
                            "metadata": {},
                        }
                    ],
                    "has_more": True,
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "re_1",
                        "payment_intent": "pi_1",
                        "status": "succeeded",
                        "amount": 500,
                        "currency": "eur",
                        "created": 1764755000,
                        "metadata": {"idempotency_key": "refund_abc"},
                    }
                ],
                "has_more": False,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        gw = StripeHttpPaymentGateway(secret_key="sk_test_123", http_client=client)
        t0 = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
        t1 = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
        pis = await gw.list_payment_intents(created_gte=t0, created_lt=t1)
        refs = await gw.list_refunds(created_gte=t0, created_lt=t1)

    assert [p.payment_intent_id for p in pis] == ["pi_1", "pi_2"]
    assert [r.stripe_refund_id for r in refs] == ["re_1"]
    assert refs[0].idempotency_key_metadata == "refund_abc"


@pytest.mark.unit
async def test_reconcile_blocks_concurrent_active_running_and_recovers_stale_running_lease() -> (
    None
):
    window_start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    window_end = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    state = _ReconcileMemoryState(window_start + timedelta(hours=12))
    _seed_order_payment(state, amount_eur=Decimal("25.00"), pi_id="pi_conc_1")

    entered_stripe = asyncio.Event()
    release_stripe = asyncio.Event()

    class _BlockingStripeGateway(_FakeReconcileStripeGateway):
        async def list_payment_intents(
            self, *, created_gte: datetime, created_lt: datetime
        ) -> list[StripePaymentIntentSnapshot]:
            entered_stripe.set()
            await release_stripe.wait()
            return await super().list_payment_intents(
                created_gte=created_gte, created_lt=created_lt
            )

    gw = _BlockingStripeGateway()
    gw.payment_intents.append(
        StripePaymentIntentSnapshot(
            payment_intent_id="pi_conc_1",
            status="succeeded",
            amount_cents=2500,
            currency="EUR",
        )
    )
    clock = [window_end + timedelta(minutes=10)]
    svc = StripeReconciliationService(
        uow_factory=lambda: _ReconcileSnapshotUoW(state),
        gateway=gw,
        repo_factory=lambda _s: _MemoryReconciliationRepo(state),
        lease_ttl=timedelta(minutes=5),
        now_fn=lambda: clock[0],
    )

    task1 = asyncio.create_task(
        svc.reconcile_window(period_start=window_start, period_end=window_end)
    )
    await entered_stripe.wait()

    # Concurrent second request sees active RUNNING lease and refuses to execute Stripe
    with pytest.raises(ConflictError) as exc_info:
        await svc.reconcile_window(period_start=window_start, period_end=window_end)
    assert exc_info.value.code == "RECONCILIATION_IN_PROGRESS"
    assert gw.fetch_calls == 0

    release_stripe.set()
    run1 = await task1
    assert run1.status == ReconciliationRunStatus.MATCHED
    assert gw.fetch_calls == 1

    # Simulate crashed worker leaving a stale RUNNING run whose lease has expired
    stored = next(iter(state.reconciliation_runs.values()))
    stored.status = ReconciliationRunStatus.RUNNING.value
    stored.locked_by = "crashed-pod"
    stored.lease_expires_at = clock[0] - timedelta(seconds=1)
    stored.completed_at = None

    # Expired lease can be reclaimed even without rerun=True
    clock[0] = clock[0] + timedelta(seconds=5)
    recovered = await svc.reconcile_window(period_start=window_start, period_end=window_end)
    assert recovered.id == run1.id
    assert recovered.status == ReconciliationRunStatus.MATCHED
    assert stored.locked_by is None
    assert stored.lease_expires_at is None
    assert gw.fetch_calls == 2


@pytest.mark.unit
async def test_reconcile_revalidates_refund_lease_under_row_lock_before_finalization() -> None:
    window_start = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    window_end = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)
    state = _ReconcileMemoryState(window_start + timedelta(hours=8))
    order_id, pmt = _seed_order_payment(state, amount_eur=Decimal("40.00"), pi_id="pi_lease_race")

    pending_id = uuid4()
    state.refunds.append(
        RefundModel(
            id=pending_id,
            payment_id=pmt.id,
            order_id=order_id,
            stripe_refund_id=None,
            amount=Decimal("10.00"),
            reason="Expired lease raced by worker",
            status=RefundStatus.PENDING.value,
            locked_by="old-worker",
            lease_expires_at=window_start + timedelta(hours=9),  # initially expired at run time
            created_at=window_start + timedelta(hours=8),
        )
    )

    gw = _FakeReconcileStripeGateway()
    gw.payment_intents.append(
        StripePaymentIntentSnapshot(
            payment_intent_id="pi_lease_race",
            status="succeeded",
            amount_cents=4000,
            currency="EUR",
            order_id_metadata=str(order_id),
            amount_received_cents=4000,
        )
    )
    gw.refunds.append(
        StripeRefundSnapshot(
            stripe_refund_id="re_race_win",
            payment_intent_id="pi_lease_race",
            status="succeeded",
            amount_cents=1000,
            currency="EUR",
            idempotency_key_metadata=f"refund_{pending_id}",
        )
    )

    run_time = window_end + timedelta(hours=1)
    raced_once = False

    def _acquire_worker_lease_before_lock() -> None:
        nonlocal raced_once
        if raced_once:
            return
        raced_once = True
        target = next(r for r in state.refunds if r.id == pending_id)
        target.locked_by = "live-refund-worker"
        target.lease_expires_at = run_time + timedelta(minutes=2)

    svc = StripeReconciliationService(
        uow_factory=lambda: _ReconcileSnapshotUoW(state),
        gateway=gw,
        repo_factory=lambda _s: _MemoryReconciliationRepo(
            state, on_lock_order=_acquire_worker_lease_before_lock
        ),
        now_fn=lambda: run_time,
    )

    run = await svc.reconcile_window(period_start=window_start, period_end=window_end)
    assert raced_once is True
    assert run.status == ReconciliationRunStatus.MISMATCH_FOUND
    assert run.summary["auto_resolved_count"] == 0
    assert run.summary["auto_resolved_refund_ids"] == []
    assert any(d["type"] == "REFUND_PENDING_ACTIVE_LEASE" for d in run.discrepancies)
    target_after = next(r for r in state.refunds if r.id == pending_id)
    assert target_after.status == RefundStatus.PENDING.value
    assert target_after.locked_by == "live-refund-worker"
    assert state.payments[order_id].amount_refunded == Decimal("0.00")


@pytest.mark.unit
async def test_stripe_gateway_list_paginated_rejects_incomplete_or_stalled_cursors() -> None:
    import httpx
    from app.modules.checkout.gateway import StripeHttpPaymentGateway

    t0 = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
    t1 = datetime(2026, 12, 4, 0, 0, tzinfo=UTC)

    # Case 1: has_more=True with empty data page must raise instead of returning truncated list
    def _empty_has_more_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [], "has_more": True})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_empty_has_more_handler)
    ) as client_empty:
        gw_empty = StripeHttpPaymentGateway(secret_key="sk_test_123", http_client=client_empty)
        with pytest.raises(ExternalServiceUnavailableError) as empty_exc:
            await gw_empty.list_payment_intents(created_gte=t0, created_lt=t1)
        assert empty_exc.value.code == "PAYMENT_STATUS_UNCERTAIN"

    # Case 2: Repeated starting_after cursor must fail closed instead of breaking early
    def _stalled_cursor_handler(request: httpx.Request) -> httpx.Response:
        if "starting_after" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "re_page_1",
                            "payment_intent": "pi_1",
                            "status": "succeeded",
                            "amount": 500,
                            "currency": "eur",
                        }
                    ],
                    "has_more": True,
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "re_page_1",
                        "payment_intent": "pi_1",
                        "status": "succeeded",
                        "amount": 500,
                        "currency": "eur",
                    }
                ],
                "has_more": True,
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_stalled_cursor_handler)
    ) as client_stalled:
        gw_stalled = StripeHttpPaymentGateway(secret_key="sk_test_123", http_client=client_stalled)
        with pytest.raises(ExternalServiceUnavailableError) as stalled_exc:
            await gw_stalled.list_refunds(created_gte=t0, created_lt=t1)
        assert stalled_exc.value.code == "PAYMENT_STATUS_UNCERTAIN"
