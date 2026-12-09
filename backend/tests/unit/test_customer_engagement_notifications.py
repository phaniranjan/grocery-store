from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import ConflictError, NotFoundError
from app.modules.audit.models import AuditLogModel
from app.modules.auth.models import UserModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.notifications.dispatchers import (
    LoggingEmailDispatcher,
    LoggingPushDispatcher,
    OutboxDispatchError,
    classify_outbox_email_category,
    render_outbox_email,
)
from app.modules.notifications.models import (
    CustomerNotificationPreferenceModel,
    DeliveryAttemptStatus,
    MarketingConsentHistoryModel,
    NotificationCategory,
    NotificationDeliveryAttemptModel,
    NotificationModel,
    NotificationStatus,
    OutboxJobModel,
)
from app.modules.notifications.schemas import (
    MarketingConsentActionRequest,
    OutboxJobStatus,
    UpdateNotificationPreferencesRequest,
)
from app.modules.notifications.service import (
    CustomerNotificationService,
    OutboxProcessorService,
)

from tests.unit.test_outbox_worker_service import (
    _MemoryDeviceTokenRepo,
    _MemoryOutboxRepo,
    _MemoryUoW,
    _NotificationsMemoryState,
)


class _EngagementMemoryState(_NotificationsMemoryState):
    def __init__(self, now: datetime) -> None:
        super().__init__(now)
        self.profiles_by_id: dict[UUID, CustomerProfileModel] = {}
        self.profiles_by_user: dict[UUID, CustomerProfileModel] = {}
        self.users_by_id: dict[UUID, UserModel] = {}
        self.prefs_by_customer: dict[UUID, CustomerNotificationPreferenceModel] = {}
        self.consent_history: list[MarketingConsentHistoryModel] = []
        self.notifications: dict[UUID, NotificationModel] = {}
        self.attempts: list[NotificationDeliveryAttemptModel] = []
        self.audit_logs: list[AuditLogModel] = []


class _MemoryEngagementUoW(_MemoryUoW):
    def __init__(self, state: _EngagementMemoryState) -> None:
        super().__init__(state)

    async def __aenter__(self) -> "_MemoryEngagementUoW":
        return self


class _MemoryCustomerNotificationRepo:
    def __init__(self, state: _EngagementMemoryState) -> None:
        self._state = state

    async def get_customer_profile_by_user_id(
        self, user_id: UUID, *, for_update: bool = False
    ) -> CustomerProfileModel | None:
        _ = for_update
        return self._state.profiles_by_user.get(user_id)

    async def get_customer_profile_by_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> CustomerProfileModel | None:
        _ = for_update
        return self._state.profiles_by_id.get(customer_id)

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None:
        return self._state.users_by_id.get(user_id)

    async def order_exists(self, order_id: UUID) -> bool:
        _ = order_id
        return True

    async def get_preference_by_customer_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> CustomerNotificationPreferenceModel | None:
        _ = for_update
        return self._state.prefs_by_customer.get(customer_id)

    async def ensure_preference(
        self,
        customer_id: UUID,
        *,
        now: datetime,
        default_marketing_consent: bool = False,
        for_update: bool = False,
    ) -> CustomerNotificationPreferenceModel:
        _ = for_update
        existing = self._state.prefs_by_customer.get(customer_id)
        if existing is not None:
            return existing
        pref = CustomerNotificationPreferenceModel(
            id=uuid4(),
            customer_id=customer_id,
            transactional_email_enabled=True,
            marketing_email_consent=default_marketing_consent,
            marketing_consent_granted_at=now if default_marketing_consent else None,
            marketing_consent_withdrawn_at=None,
            marketing_consent_source="LEGACY_PROFILE" if default_marketing_consent else None,
            created_at=now,
            updated_at=now,
        )
        self._state.prefs_by_customer[customer_id] = pref
        return pref

    async def list_consent_history(
        self, customer_id: UUID, *, limit: int = 25
    ) -> list[MarketingConsentHistoryModel]:
        rows = [h for h in self._state.consent_history if h.customer_id == customer_id]
        rows.sort(key=lambda r: r.recorded_at, reverse=True)
        return rows[:limit]

    async def add_consent_history(
        self, entry: MarketingConsentHistoryModel
    ) -> MarketingConsentHistoryModel:
        self._state.consent_history.append(entry)
        return entry

    async def add_audit_log(self, entry: AuditLogModel) -> None:
        self._state.audit_logs.append(entry)

    async def get_or_create_notification_for_outbox(
        self, *, idempotency_key: str, notification: NotificationModel
    ) -> NotificationModel:
        for row in self._state.notifications.values():
            if row.idempotency_key == idempotency_key:
                return row
        self._state.notifications[notification.id] = notification
        return notification

    async def get_notification_by_id(
        self, notification_id: UUID, *, for_update: bool = False
    ) -> NotificationModel | None:
        _ = for_update
        return self._state.notifications.get(notification_id)

    async def get_notification_by_outbox_job_id(
        self, outbox_job_id: UUID, *, for_update: bool = False
    ) -> NotificationModel | None:
        _ = for_update
        for row in self._state.notifications.values():
            if row.outbox_job_id == outbox_job_id:
                return row
        return None

    async def add_delivery_attempt(
        self, attempt: NotificationDeliveryAttemptModel
    ) -> NotificationDeliveryAttemptModel:
        self._state.attempts.append(attempt)
        return attempt

    async def list_delivery_attempts(
        self, notification_id: UUID
    ) -> list[NotificationDeliveryAttemptModel]:
        rows = [a for a in self._state.attempts if a.notification_id == notification_id]
        rows.sort(key=lambda a: a.attempt_number)
        return rows

    async def list_notifications_for_customer(
        self,
        customer_id: UUID,
        *,
        category: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[NotificationModel], int]:
        rows = [
            n
            for n in self._state.notifications.values()
            if n.customer_id == customer_id and (category is None or n.category == category)
        ]
        rows.sort(key=lambda n: n.created_at, reverse=True)
        return rows[offset : offset + limit], len(rows)

    async def list_admin_notifications(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        event_type: str | None = None,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[NotificationModel], int, dict[str, int]]:
        rows = [
            n
            for n in self._state.notifications.values()
            if (status is None or n.status == status)
            and (category is None or n.category == category)
            and (event_type is None or n.event_type == event_type)
            and (order_id is None or n.order_id == order_id)
            and (customer_id is None or n.customer_id == customer_id)
        ]
        rows.sort(key=lambda n: n.created_at, reverse=True)
        all_rows = list(self._state.notifications.values())
        counts = {
            s: sum(1 for row in all_rows if row.status == s)
            for s in ("PENDING", "SENT", "FAILED", "DEAD_LETTER", "SKIPPED")
        }
        return rows[offset : offset + limit], len(rows), counts

    async def get_outbox_job_by_id(
        self, job_id: UUID, *, for_update: bool = False
    ) -> OutboxJobModel | None:
        _ = for_update
        return self._state.jobs.get(job_id)

    async def enqueue_outbox_job(self, job: OutboxJobModel) -> bool:
        return await _MemoryOutboxRepo(self._state).enqueue_idempotent(job)

    async def mark_dead_letter_for_outbox_job(
        self, outbox_job_id: UUID, *, now: datetime, reason: str
    ) -> None:
        for n in self._state.notifications.values():
            if n.outbox_job_id == outbox_job_id and n.status in ("PENDING", "FAILED"):
                n.status = NotificationStatus.DEAD_LETTER.value
                n.failed_at = now
                n.last_error = reason


class _SpyEmailProvider(LoggingEmailDispatcher):
    provider_name = "spy_local"

    def __init__(self, *, fail_times: int = 0, permanent: bool = False) -> None:
        self.fail_times = fail_times
        self.permanent = permanent
        self.sent: list[dict[str, Any]] = []

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        if self.fail_times > 0:
            self.fail_times -= 1
            raise OutboxDispatchError("Simulated email outage", permanent=self.permanent)
        self.sent.append(
            {
                "to_email": to_email,
                "subject": subject,
                "body_text": body_text,
                "body_html": body_html,
            }
        )


def _seed_customer(
    state: _EngagementMemoryState, *, marketing_opt_in: bool = False
) -> tuple[UUID, UUID]:
    user_id = uuid4()
    customer_id = uuid4()
    user = UserModel(
        id=user_id,
        email="shopper@grocerystore.ie",
        password_hash="hash",
        role="CUSTOMER",
        is_active=True,
        created_at=state.now,
        updated_at=state.now,
    )
    profile = CustomerProfileModel(
        id=customer_id,
        user_id=user_id,
        first_name="Aoife",
        last_name="Murphy",
        phone="+353871234567",
        default_substitution_pref="ALLOW_SIMILAR",
        marketing_opt_in=marketing_opt_in,
        created_at=state.now,
        updated_at=state.now,
    )
    state.users_by_id[user_id] = user
    state.profiles_by_id[customer_id] = profile
    state.profiles_by_user[user_id] = profile
    return user_id, customer_id


@pytest.mark.unit
def test_email_templates_brand_separation_and_xss_escaping() -> None:
    tx_rendered = render_outbox_email(
        "SEND_EMAIL",
        {
            "event": "ORDER_CONFIRMED",
            "order_number": "GC-2026-0001",
            "total_amount": "45.50",
        },
        outbox_encryption_key="test-key",
    )
    assert tx_rendered.category == NotificationCategory.TRANSACTIONAL
    assert "GC-2026-0001" in tx_rendered.subject
    assert tx_rendered.body_html is not None
    assert "Grocery Store" in tx_rendered.body_html
    assert "Transactional Account &amp; Order Update" in tx_rendered.body_html

    mkt_rendered = render_outbox_email(
        "SEND_EMAIL",
        {
            "category": "MARKETING",
            "event": "PROMOTIONAL_OFFER",
            "subject": "Fresh Weekend <script>alert(1)</script> Deals",
            "body": "Enjoy 15% off artisan dairy.",
        },
        outbox_encryption_key="test-key",
    )
    assert mkt_rendered.category == NotificationCategory.MARKETING
    assert mkt_rendered.body_html is not None
    assert "Promotional &amp; Rewards Offer" in mkt_rendered.body_html
    assert "<script>" not in mkt_rendered.body_html
    assert "&lt;script&gt;" in mkt_rendered.body_html
    assert (
        classify_outbox_email_category("SEND_EMAIL", {"event": "LOYALTY_ANNOUNCEMENT"})
        == NotificationCategory.MARKETING
    )


@pytest.mark.unit
async def test_consent_separation_withdrawal_and_transactional_independence() -> None:
    now = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    state = _EngagementMemoryState(now)
    user_id, customer_id = _seed_customer(state, marketing_opt_in=False)

    svc = CustomerNotificationService(
        uow_factory=lambda: _MemoryEngagementUoW(state),
        repo_factory=lambda _s: _MemoryCustomerNotificationRepo(state),
        now_fn=lambda: state.now,
    )
    provider = _SpyEmailProvider()
    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryEngagementUoW(state),
        email_dispatcher=provider,
        push_dispatcher=LoggingPushDispatcher(),
        outbox_encryption_key="unit-test-key-32-chars-minimum-len",
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        notification_repo_factory=lambda _s: _MemoryCustomerNotificationRepo(state),
        now_fn=lambda: state.now,
        jitter_fn=lambda _d: 0.0,
    )

    # 1. Account defaults: transactional enabled, marketing consent FALSE
    prefs = await svc.get_customer_preferences(user_id)
    assert prefs.transactional_email_enabled is True
    assert prefs.marketing_email_consent is False
    assert prefs.marketing_consent_granted_at is None
    assert len(prefs.consent_history) == 0

    # Marketing enqueue blocked without consent
    enqueued_unconsented = await svc.enqueue_marketing_notification(
        customer_id=customer_id,
        event_type="PROMOTIONAL_OFFER",
        campaign_key="winter-1",
        subject="Winter Offer",
        body="Save 10%",
    )
    assert enqueued_unconsented is False

    # 2. Explicit opt-in grants marketing consent & records immutable history + audit log
    state.now = now + timedelta(minutes=2)
    granted = await svc.record_marketing_consent(
        user_id,
        MarketingConsentActionRequest(consent_granted=True, source="notifications_page"),
    )
    assert granted.marketing_email_consent is True
    assert granted.marketing_consent_granted_at == state.now
    assert granted.marketing_consent_source == "NOTIFICATIONS_PAGE"
    assert len(granted.consent_history) == 1
    assert granted.consent_history[0].consent_granted is True

    # Enqueue while consented -> allowed
    enqueued_ok = await svc.enqueue_marketing_notification(
        customer_id=customer_id,
        event_type="PROMOTIONAL_OFFER",
        campaign_key="winter-1",
        subject="Winter Offer",
        body="Save 10%",
    )
    assert enqueued_ok is True

    # Customer withdraws consent BEFORE worker runs -> worker must SKIP marketing email!
    state.now = now + timedelta(minutes=3)
    withdrawn = await svc.update_customer_preferences(
        user_id,
        UpdateNotificationPreferencesRequest(
            marketing_email_consent=False,
            consent_source="notifications_page",
        ),
    )
    assert withdrawn.marketing_email_consent is False
    assert withdrawn.marketing_consent_withdrawn_at == state.now
    assert withdrawn.transactional_email_enabled is True
    assert len(withdrawn.consent_history) == 2

    # Also enqueue a transactional order confirmation
    tx_job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"order_confirmed:{uuid4()}",
        payload={
            "event": "ORDER_CONFIRMED",
            "order_id": str(uuid4()),
            "order_number": "GC-2026-7777",
            "customer_id": str(customer_id),
            "total_amount": "32.00",
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=state.now,
        created_at=state.now,
    )
    await _MemoryOutboxRepo(state).enqueue_idempotent(tx_job)

    tick = await processor.process_next_batch(worker_id="w1")
    assert tick.sent == 2  # Outbox marks skipped marketing job completed cleanly without retrying
    assert len(provider.sent) == 1
    assert "GC-2026-7777" in provider.sent[0]["subject"]

    notifs = list(state.notifications.values())
    mkt_notif = next(n for n in notifs if n.category == NotificationCategory.MARKETING.value)
    tx_notif = next(n for n in notifs if n.category == NotificationCategory.TRANSACTIONAL.value)
    assert mkt_notif.status == NotificationStatus.SKIPPED.value
    assert mkt_notif.skip_reason == "MARKETING_CONSENT_REQUIRED"
    assert tx_notif.status == NotificationStatus.SENT.value


@pytest.mark.unit
async def test_outbox_duplicate_replay_idempotency_and_transient_retry_recovery() -> None:
    now = datetime(2026, 12, 8, 11, 0, tzinfo=UTC)
    state = _EngagementMemoryState(now)
    _user_id, customer_id = _seed_customer(state)
    order_id = uuid4()

    provider = _SpyEmailProvider(fail_times=1)
    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryEngagementUoW(state),
        email_dispatcher=provider,
        push_dispatcher=LoggingPushDispatcher(),
        outbox_encryption_key="unit-test-key-32-chars-minimum-len",
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        notification_repo_factory=lambda _s: _MemoryCustomerNotificationRepo(state),
        now_fn=lambda: state.now,
        jitter_fn=lambda _d: 0.0,
    )
    svc = CustomerNotificationService(
        uow_factory=lambda: _MemoryEngagementUoW(state),
        repo_factory=lambda _s: _MemoryCustomerNotificationRepo(state),
        now_fn=lambda: state.now,
    )

    job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"order_delivered:{order_id}",
        payload={
            "event": "ORDER_DELIVERED",
            "order_id": str(order_id),
            "order_number": "GC-2026-8888",
            "customer_id": str(customer_id),
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    await _MemoryOutboxRepo(state).enqueue_idempotent(job)

    # First tick fails transiently
    first_tick = await processor.process_next_batch(worker_id="w1")
    assert first_tick.retried == 1
    assert len(provider.sent) == 0
    notif = next(iter(state.notifications.values()))
    assert notif.status == NotificationStatus.FAILED.value
    assert notif.attempts == 1
    assert notif.last_error == "Simulated email outage"

    # Manager retries manually while failed -> succeeds next tick
    retry_resp = await svc.retry_admin_notification(
        notif.id, actor_user_id=uuid4(), actor_role="STORE_MANAGER"
    )
    assert retry_resp.requeued is True

    second_tick = await processor.process_next_batch(worker_id="w1")
    assert second_tick.sent == 1
    assert len(provider.sent) == 1
    assert notif.status == NotificationStatus.SENT.value
    assert notif.attempts == 2
    assert len(state.attempts) == 2
    assert state.attempts[0].status == DeliveryAttemptStatus.FAILED.value
    assert state.attempts[1].status == DeliveryAttemptStatus.SUCCEEDED.value

    # Duplicate outbox job with same dedupe_key or manual retry on SENT -> no duplicate send
    with pytest.raises(ConflictError, match="cannot be retried"):
        await svc.retry_admin_notification(
            notif.id, actor_user_id=uuid4(), actor_role="STORE_MANAGER"
        )

    replay_job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=None,
        payload=dict(job.payload),
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=state.now,
        created_at=state.now,
    )
    # Force identical idempotency key scenario via dedupe_key reuse in separate job
    replay_job.dedupe_key = f"order_delivered:{order_id}"
    assert await _MemoryOutboxRepo(state).enqueue_idempotent(replay_job) is False

    # Missing profile fails cleanly with NotFoundError
    with pytest.raises(NotFoundError):
        await svc.get_customer_preferences(uuid4())


@pytest.mark.unit
async def test_repeated_consent_submissions_and_unrelated_updates_preserve_timestamps() -> None:
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    state = _EngagementMemoryState(now)
    user_id, _customer_id = _seed_customer(state, marketing_opt_in=False)

    svc = CustomerNotificationService(
        uow_factory=lambda: _MemoryEngagementUoW(state),
        repo_factory=lambda _s: _MemoryCustomerNotificationRepo(state),
        now_fn=lambda: state.now,
    )

    # Initial transition: False -> True sets granted_at & source and appends 1 history row
    t1 = now + timedelta(minutes=5)
    state.now = t1
    granted = await svc.record_marketing_consent(
        user_id,
        MarketingConsentActionRequest(consent_granted=True, source="checkout"),
    )
    assert granted.marketing_email_consent is True
    assert granted.marketing_consent_granted_at == t1
    assert granted.marketing_consent_withdrawn_at is None
    assert granted.marketing_consent_source == "CHECKOUT"
    assert len(granted.consent_history) == 1

    # Repeated opt-in (True -> True) with different source must NOT overwrite granted_at or source
    t2 = now + timedelta(minutes=15)
    state.now = t2
    repeated_in = await svc.record_marketing_consent(
        user_id,
        MarketingConsentActionRequest(consent_granted=True, source="notifications_page"),
    )
    assert repeated_in.marketing_consent_granted_at == t1
    assert repeated_in.marketing_consent_withdrawn_at is None
    assert repeated_in.marketing_consent_source == "CHECKOUT"
    assert len(repeated_in.consent_history) == 1
    assert len(state.audit_logs) == 1

    # Unrelated transactional-only update must NOT touch consent timestamps, source, or history
    t3 = now + timedelta(minutes=25)
    state.now = t3
    tx_only = await svc.update_customer_preferences(
        user_id,
        UpdateNotificationPreferencesRequest(
            transactional_email_enabled=False,
            consent_source="notifications_page",
        ),
    )
    assert tx_only.transactional_email_enabled is False
    assert tx_only.marketing_consent_granted_at == t1
    assert tx_only.marketing_consent_withdrawn_at is None
    assert tx_only.marketing_consent_source == "CHECKOUT"
    assert len(tx_only.consent_history) == 1

    # Transition True -> False sets withdrawn_at, preserves granted_at, and appends 2nd history row
    t4 = now + timedelta(minutes=35)
    state.now = t4
    withdrawn = await svc.update_customer_preferences(
        user_id,
        UpdateNotificationPreferencesRequest(
            marketing_email_consent=False,
            consent_source="notifications_page",
        ),
    )
    assert withdrawn.marketing_email_consent is False
    assert withdrawn.marketing_consent_granted_at == t1
    assert withdrawn.marketing_consent_withdrawn_at == t4
    assert withdrawn.marketing_consent_source == "NOTIFICATIONS_PAGE"
    assert len(withdrawn.consent_history) == 2

    # Repeated opt-out (False -> False) must NOT overwrite withdrawn_at or source or append history
    t5 = now + timedelta(minutes=45)
    state.now = t5
    repeated_out = await svc.update_customer_preferences(
        user_id,
        UpdateNotificationPreferencesRequest(
            transactional_email_enabled=True,
            marketing_email_consent=False,
            consent_source="email_footer",
        ),
    )
    assert repeated_out.transactional_email_enabled is True
    assert repeated_out.marketing_consent_granted_at == t1
    assert repeated_out.marketing_consent_withdrawn_at == t4
    assert repeated_out.marketing_consent_source == "NOTIFICATIONS_PAGE"
    assert len(repeated_out.consent_history) == 2


@pytest.mark.unit
async def test_delivery_error_sanitizes_recipient_email_and_tx2_crash_recovers_at_least_once() -> (
    None
):
    now = datetime(2026, 12, 8, 13, 0, tzinfo=UTC)
    state = _EngagementMemoryState(now)
    _user_id, customer_id = _seed_customer(state)

    class _EmailEchoFailingProvider:
        provider_name = "echo_fail_once"

        def __init__(self) -> None:
            self.calls = 0
            self.accepted: list[tuple[str, str]] = []

        async def send_email(
            self,
            *,
            to_email: str,
            subject: str,
            body_text: str,
            body_html: str | None = None,
        ) -> None:
            del body_text, body_html
            self.calls += 1
            if self.calls == 1:
                raise OutboxDispatchError(
                    f"550 Address blacklisted for {to_email} / contact support@other.ie"
                )
            self.accepted.append((to_email, subject))

    provider = _EmailEchoFailingProvider()

    class _FailingSecondCommitUoW(_MemoryEngagementUoW):
        fail_commit = False

        async def commit(self) -> None:
            if type(self).fail_commit:
                type(self).fail_commit = False
                raise RuntimeError("Simulated DB connection drop during Tx2 outcome commit")
            await super().commit()

    def _uow_factory() -> _MemoryEngagementUoW:
        return _FailingSecondCommitUoW(state)

    processor = OutboxProcessorService(
        uow_factory=_uow_factory,
        email_dispatcher=provider,
        push_dispatcher=LoggingPushDispatcher(),
        outbox_encryption_key="unit-test-key-32-chars-minimum-len",
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        notification_repo_factory=lambda _s: _MemoryCustomerNotificationRepo(state),
        now_fn=lambda: state.now,
        jitter_fn=lambda _d: 0.0,
    )

    job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"order_confirmed:{uuid4()}",
        payload={
            "event": "ORDER_CONFIRMED",
            "order_id": str(uuid4()),
            "order_number": "GC-2026-ATLEAST1",
            "customer_id": str(customer_id),
            "total_amount": "24.50",
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    await _MemoryOutboxRepo(state).enqueue_idempotent(job)

    # 1. Provider echoes email address on failure -> persisted error must redact emails
    tick1 = await processor.process_next_batch(worker_id="w1")
    assert tick1.retried == 1
    notif = next(iter(state.notifications.values()))
    assert notif.last_error is not None
    assert "shopper@grocerystore.ie" not in notif.last_error
    assert "[REDACTED_EMAIL]" in notif.last_error
    assert state.attempts[0].error_message == notif.last_error

    # 2. Next attempt: provider accepts email, but Tx2 outcome commit fails before persisting SENT.
    state.now = now + timedelta(minutes=1)
    notif.status = NotificationStatus.PENDING.value
    # Simulate fail on Tx2 outcome commit: Tx1 (2nd commit in tick) is allowed, Tx2 (3rd) fails!
    commit_count = [0]
    original_commit = _MemoryEngagementUoW.commit

    async def _targeted_commit(self: _MemoryEngagementUoW) -> None:
        commit_count[0] += 1
        # Commit order in tick: 1=claim, 2=Tx1 authorize, 3=Tx2 notification outcome (FAIL!)
        if commit_count[0] == 3:
            # Mirror PostgreSQL transaction rollback of in-memory ORM mutations from Tx2.
            notif.status = NotificationStatus.PENDING.value
            notif.sent_at = None
            notif.attempts = 1
            if (
                state.attempts
                and state.attempts[-1].status == DeliveryAttemptStatus.SUCCEEDED.value
            ):
                state.attempts.pop()
            raise RuntimeError("Simulated DB failure recording Tx2 outcome")
        await original_commit(self)

    _FailingSecondCommitUoW.commit = _targeted_commit  # type: ignore[method-assign]
    try:
        tick2 = await processor.process_next_batch(worker_id="w1")
    finally:
        _FailingSecondCommitUoW.commit = original_commit  # type: ignore[method-assign]

    assert tick2.retried == 1
    assert len(provider.accepted) == 1  # External provider already accepted email once!
    assert job.status == OutboxJobStatus.PENDING.value
    assert notif.status == NotificationStatus.PENDING.value

    # 3. Recovery retry executes again -> at-least-once delivery sends 2nd time and records SENT.
    state.now = now + timedelta(minutes=5)
    tick3 = await processor.process_next_batch(worker_id="w1")
    assert tick3.sent == 1
    assert len(provider.accepted) == 2
    assert notif.status == NotificationStatus.SENT.value
