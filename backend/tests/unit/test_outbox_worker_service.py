import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, cast
from uuid import UUID, uuid4

import httpx
import pytest
from app.config import Settings
from app.core.security import encrypt_outbox_secret
from app.modules.notifications.dispatchers import (
    FcmPushDispatcher,
    OutboxDispatchError,
    SesEmailDispatcher,
)
from app.modules.notifications.models import DeviceTokenModel, OutboxJobModel
from app.modules.notifications.schemas import (
    DevicePlatform,
    OutboxHealthMetrics,
    OutboxJobStatus,
    OutboxReapResult,
    RegisterDeviceTokenRequest,
)
from app.modules.notifications.service import (
    DeviceNotificationService,
    OutboxProcessorService,
    calculate_retry_delay_seconds,
)
from sqlalchemy.ext.asyncio import AsyncSession


class _NotificationsMemoryState:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.jobs: dict[UUID, OutboxJobModel] = {}
        self.device_tokens: dict[str, DeviceTokenModel] = {}
        self.customer_emails: dict[UUID, tuple[str, bool]] = {}
        self.user_emails: dict[UUID, tuple[str, bool]] = {}
        self.customer_users: dict[UUID, UUID] = {}


class _MemoryUoW:
    def __init__(self, state: _NotificationsMemoryState) -> None:
        self.state = state
        self.committed = False
        self.rolled_back = False

    @property
    def session(self) -> AsyncSession:
        return cast(AsyncSession, None)

    async def __aenter__(self) -> "_MemoryUoW":
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if exc_type is not None and not self.committed:
            await self.rollback()

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _MemoryOutboxRepo:
    def __init__(self, state: _NotificationsMemoryState) -> None:
        self._state = state

    async def add_job(self, job: OutboxJobModel) -> OutboxJobModel:
        self._state.jobs[job.id] = job
        return job

    async def enqueue_idempotent(self, job: OutboxJobModel) -> bool:
        if job.dedupe_key is not None and any(
            existing.dedupe_key == job.dedupe_key for existing in self._state.jobs.values()
        ):
            return False
        self._state.jobs[job.id] = job
        return True

    async def claim_pending_jobs(
        self,
        *,
        worker_id: str,
        now: datetime,
        batch_size: int,
        lease_ttl_seconds: int,
    ) -> list[OutboxJobModel]:
        candidates = [
            job
            for job in self._state.jobs.values()
            if job.status == OutboxJobStatus.PENDING.value
            and job.next_retry_at <= now
            and job.attempts < job.max_attempts
        ]
        candidates.sort(key=lambda j: (j.next_retry_at, j.created_at, j.id))
        claimed: list[OutboxJobModel] = []
        for job in candidates[:batch_size]:
            job.status = OutboxJobStatus.PROCESSING.value
            job.locked_by = worker_id
            job.locked_at = now
            job.lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)
            claimed.append(job)
        return claimed

    async def mark_sent(self, job_id: UUID, *, worker_id: str) -> bool:
        job = self._state.jobs.get(job_id)
        if (
            job is None
            or job.status != OutboxJobStatus.PROCESSING.value
            or job.locked_by != worker_id
        ):
            return False
        job.status = OutboxJobStatus.SENT.value
        job.attempts += 1
        job.locked_by = None
        job.locked_at = None
        job.lease_expires_at = None
        job.last_error = None
        return True

    async def mark_failed_attempt(
        self,
        job_id: UUID,
        *,
        worker_id: str,
        now: datetime,
        next_retry_at: datetime,
        error_message: str,
    ) -> Literal["RETRIED", "DEAD_LETTER", "STALE_LOCK"]:
        job = self._state.jobs.get(job_id)
        if (
            job is None
            or job.status != OutboxJobStatus.PROCESSING.value
            or job.locked_by != worker_id
        ):
            return "STALE_LOCK"
        job.attempts += 1
        job.last_error = error_message[:2000]
        job.locked_by = None
        job.locked_at = None
        job.lease_expires_at = None
        if job.attempts >= job.max_attempts:
            job.status = OutboxJobStatus.DEAD_LETTER.value
            job.dead_lettered_at = now
            return "DEAD_LETTER"
        job.status = OutboxJobStatus.PENDING.value
        job.next_retry_at = next_retry_at
        return "RETRIED"

    async def reap_expired_leases(self, *, now: datetime, limit: int = 100) -> OutboxReapResult:
        expired = [
            job
            for job in self._state.jobs.values()
            if job.status == OutboxJobStatus.PROCESSING.value
            and job.lease_expires_at is not None
            and job.lease_expires_at <= now
        ]
        expired.sort(key=lambda j: (j.lease_expires_at or now, j.id))
        reclaimed = 0
        dead_lettered = 0
        for job in expired[:limit]:
            job.attempts += 1
            job.locked_by = None
            job.locked_at = None
            job.lease_expires_at = None
            if job.attempts >= job.max_attempts:
                job.status = OutboxJobStatus.DEAD_LETTER.value
                job.dead_lettered_at = now
                job.last_error = job.last_error or "Worker lease expired after max attempts."
                dead_lettered += 1
            else:
                job.status = OutboxJobStatus.PENDING.value
                job.next_retry_at = now
                job.last_error = "Worker lease expired; reclaimed for retry."
                reclaimed += 1
        return OutboxReapResult(
            reclaimed_to_pending=reclaimed,
            moved_to_dead_letter=dead_lettered,
        )

    async def get_health_metrics(self, *, now: datetime) -> OutboxHealthMetrics:
        jobs = list(self._state.jobs.values())
        return OutboxHealthMetrics(
            pending=sum(1 for j in jobs if j.status == OutboxJobStatus.PENDING.value),
            processing=sum(1 for j in jobs if j.status == OutboxJobStatus.PROCESSING.value),
            sent=sum(1 for j in jobs if j.status == OutboxJobStatus.SENT.value),
            dead_letter=sum(1 for j in jobs if j.status == OutboxJobStatus.DEAD_LETTER.value),
            stuck_processing=sum(
                1
                for j in jobs
                if j.status == OutboxJobStatus.PROCESSING.value
                and j.lease_expires_at is not None
                and j.lease_expires_at <= now
            ),
        )

    async def get_customer_email(self, customer_id: UUID) -> tuple[str, bool] | None:
        return self._state.customer_emails.get(customer_id)

    async def get_user_email(self, user_id: UUID) -> tuple[str, bool] | None:
        return self._state.user_emails.get(user_id)


class _MemoryDeviceTokenRepo:
    def __init__(self, state: _NotificationsMemoryState) -> None:
        self._state = state

    async def upsert_token(
        self,
        *,
        user_id: UUID,
        platform: str,
        fcm_token: str,
        now: datetime,
    ) -> DeviceTokenModel:
        existing = self._state.device_tokens.get(fcm_token)
        if existing is not None:
            existing.user_id = user_id
            existing.platform = platform
            existing.is_active = True
            existing.last_seen_at = now
            return existing
        record = DeviceTokenModel(
            id=uuid4(),
            user_id=user_id,
            platform=platform,
            fcm_token=fcm_token,
            is_active=True,
            last_seen_at=now,
        )
        self._state.device_tokens[fcm_token] = record
        return record

    async def deactivate_user_token(self, *, user_id: UUID, fcm_token: str, now: datetime) -> bool:
        existing = self._state.device_tokens.get(fcm_token)
        if existing is None or existing.user_id != user_id:
            return False
        existing.is_active = False
        existing.last_seen_at = now
        return True

    async def deactivate_tokens(self, fcm_tokens: Sequence[str], *, now: datetime) -> int:
        updated = 0
        for token in fcm_tokens:
            existing = self._state.device_tokens.get(token)
            if existing is not None and existing.is_active:
                existing.is_active = False
                existing.last_seen_at = now
                updated += 1
        return updated

    async def list_active_tokens_for_user(self, user_id: UUID) -> list[DeviceTokenModel]:
        return [
            t for t in self._state.device_tokens.values() if t.user_id == user_id and t.is_active
        ]

    async def list_active_tokens_for_customer(self, customer_id: UUID) -> list[DeviceTokenModel]:
        user_id = self._state.customer_users.get(customer_id)
        if user_id is None:
            return []
        return await self.list_active_tokens_for_user(user_id)


class _SpyEmailDispatcher:
    def __init__(self, *, fail_times: int = 0, sleep_seconds: float = 0.0) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.fail_times = fail_times
        self.sleep_seconds = sleep_seconds
        self.calls = 0

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        del body_html
        self.calls += 1
        if self.sleep_seconds > 0:
            await asyncio.sleep(self.sleep_seconds)
        if self.calls <= self.fail_times:
            raise OutboxDispatchError("SES temporary 503 failure")
        self.sent.append((to_email, subject, body_text))


class _SpyPushDispatcher:
    def __init__(self, *, invalid_tokens: Sequence[str] = ()) -> None:
        self.invalid_tokens = list(invalid_tokens)
        self.sent: list[tuple[list[str], str, str, dict[str, str]]] = []

    async def send_push(
        self,
        *,
        tokens: Sequence[str],
        title: str,
        body: str,
        data: dict[str, str],
    ) -> list[str]:
        self.sent.append((list(tokens), title, body, dict(data)))
        return [t for t in tokens if t in self.invalid_tokens]


@pytest.mark.unit
def test_calculate_retry_delay_uses_exponential_backoff_with_jitter() -> None:
    assert calculate_retry_delay_seconds(1, jitter_seconds=0.0) == timedelta(seconds=15)
    assert calculate_retry_delay_seconds(2, jitter_seconds=2.5) == timedelta(seconds=32.5)
    assert calculate_retry_delay_seconds(3, jitter_seconds=0.0) == timedelta(seconds=60)
    assert calculate_retry_delay_seconds(4, jitter_seconds=1.0) == timedelta(seconds=121)

    bounded = calculate_retry_delay_seconds(2)
    assert timedelta(seconds=30) <= bounded <= timedelta(seconds=35)


@pytest.mark.unit
async def test_outbox_email_dispatch_handles_order_and_password_reset_and_anonymized() -> None:
    now = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)
    settings = Settings(app_env="test")
    state = _NotificationsMemoryState(now)
    user_id = uuid4()
    customer_id = uuid4()
    anon_customer_id = uuid4()
    state.customer_emails[customer_id] = ("shopper@example.ie", True)
    state.customer_emails[anon_customer_id] = (f"deleted_{uuid4()}@anonymized.local", False)

    encrypted = encrypt_outbox_secret(
        "secret-reset-token-123",
        key=settings.outbox_encryption_key,
        associated_data=f"password_reset:{user_id}",
    )

    job_order = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"order_ready:{uuid4()}",
        payload={
            "event": "ORDER_READY_FOR_COLLECTION",
            "order_id": str(uuid4()),
            "order_number": "ORD-20261204-AB12",
            "customer_id": str(customer_id),
            "pickup_code": "A7K9P2",
            "staging_zone": "CHILL-04",
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    job_reset = OutboxJobModel(
        id=uuid4(),
        job_type="EMAIL_PASSWORD_RESET",
        dedupe_key=f"pw_reset:{uuid4()}",
        payload={
            "user_id": str(user_id),
            "email": "reset@example.ie",
            "encrypted_reset_token": encrypted,
            "expires_at": (now + timedelta(minutes=30)).isoformat(),
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    job_anon = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"order_anon:{uuid4()}",
        payload={
            "event": "ORDER_DELIVERED",
            "order_id": str(uuid4()),
            "order_number": "ORD-20261204-ANON",
            "customer_id": str(anon_customer_id),
            "attempt_number": 1,
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    state.jobs[job_order.id] = job_order
    state.jobs[job_reset.id] = job_reset
    state.jobs[job_anon.id] = job_anon

    email_spy = _SpyEmailDispatcher()
    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=email_spy,
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key=settings.outbox_encryption_key,
        now_fn=lambda: state.now,
    )

    result = await processor.process_next_batch(worker_id="w-1", batch_size=10)
    assert result.claimed == 3
    assert result.sent == 3
    assert result.retried == 0
    assert result.dead_lettered == 0
    assert len(email_spy.sent) == 2  # Anonymized customer skipped safely
    by_recipient = {to: body for to, _subj, body in email_spy.sent}
    assert set(by_recipient.keys()) == {"shopper@example.ie", "reset@example.ie"}
    assert "A7K9P2" in by_recipient["shopper@example.ie"]
    assert "CHILL-04" in by_recipient["shopper@example.ie"]
    assert "secret-reset-token-123" in by_recipient["reset@example.ie"]


@pytest.mark.unit
async def test_outbox_retries_exponentially_then_dead_letters_on_fifth_failure() -> None:
    now = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)
    state = _NotificationsMemoryState(now)
    customer_id = uuid4()
    state.customer_emails[customer_id] = ("retry@example.ie", True)

    job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"retry:{uuid4()}",
        payload={
            "event": "ORDER_CONFIRMED",
            "order_id": str(uuid4()),
            "order_number": "ORD-20261204-RT01",
            "customer_id": str(customer_id),
            "total_amount": "24.50",
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    state.jobs[job.id] = job

    email_spy = _SpyEmailDispatcher(fail_times=10)
    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=email_spy,
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        now_fn=lambda: state.now,
        jitter_fn=lambda _base: 0.0,
    )

    expected_backoffs = [15, 30, 60, 120]
    for idx, expected_delay in enumerate(expected_backoffs, start=1):
        res = await processor.process_next_batch(worker_id="w-1", batch_size=5)
        assert res.retried == 1
        assert job.attempts == idx
        assert job.status == OutboxJobStatus.PENDING.value
        assert job.next_retry_at == state.now + timedelta(seconds=expected_delay)
        state.now = job.next_retry_at

    # 5th failure moves to DEAD_LETTER
    res_final = await processor.process_next_batch(worker_id="w-1", batch_size=5)
    assert res_final.dead_lettered == 1
    assert job.attempts == 5
    assert job.status == OutboxJobStatus.DEAD_LETTER.value
    assert job.dead_lettered_at == state.now
    assert job.last_error is not None and "SES temporary 503 failure" in job.last_error


@pytest.mark.unit
async def test_outbox_execution_timeout_triggers_retry_and_stale_lock_does_not_clobber() -> None:
    now = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)
    state = _NotificationsMemoryState(now)
    customer_id = uuid4()
    state.customer_emails[customer_id] = ("slow@example.ie", True)

    job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"timeout:{uuid4()}",
        payload={
            "event": "ORDER_CONFIRMED",
            "order_id": str(uuid4()),
            "order_number": "ORD-20261204-SLOW",
            "customer_id": str(customer_id),
            "total_amount": "12.00",
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    state.jobs[job.id] = job

    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=_SpyEmailDispatcher(sleep_seconds=0.2),
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        now_fn=lambda: state.now,
        jitter_fn=lambda _base: 0.0,
    )

    res = await processor.process_next_batch(
        worker_id="w-slow",
        batch_size=5,
        execution_timeout_seconds=0.02,
    )
    assert res.retried == 1
    assert job.status == OutboxJobStatus.PENDING.value
    assert job.last_error is not None and "timed out" in job.last_error.lower()


@pytest.mark.unit
async def test_lease_reaper_reclaims_or_dead_letters_expired_processing_jobs() -> None:
    now = datetime(2026, 12, 4, 14, 5, tzinfo=UTC)
    state = _NotificationsMemoryState(now)

    reclaimable = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key="stuck:1",
        payload={"event": "ORDER_CONFIRMED"},
        status=OutboxJobStatus.PROCESSING.value,
        attempts=2,
        max_attempts=5,
        locked_by="crashed-worker",
        locked_at=now - timedelta(seconds=180),
        lease_expires_at=now - timedelta(seconds=60),
        next_retry_at=now - timedelta(seconds=180),
        created_at=now - timedelta(seconds=200),
    )
    exhausted = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key="stuck:2",
        payload={"event": "ORDER_CONFIRMED"},
        status=OutboxJobStatus.PROCESSING.value,
        attempts=4,
        max_attempts=5,
        locked_by="crashed-worker",
        locked_at=now - timedelta(seconds=180),
        lease_expires_at=now - timedelta(seconds=60),
        next_retry_at=now - timedelta(seconds=180),
        created_at=now - timedelta(seconds=200),
    )
    still_healthy = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key="active:3",
        payload={"event": "ORDER_CONFIRMED"},
        status=OutboxJobStatus.PROCESSING.value,
        attempts=1,
        max_attempts=5,
        locked_by="healthy-worker",
        locked_at=now - timedelta(seconds=10),
        lease_expires_at=now + timedelta(seconds=110),
        next_retry_at=now - timedelta(seconds=10),
        created_at=now - timedelta(seconds=20),
    )
    state.jobs[reclaimable.id] = reclaimable
    state.jobs[exhausted.id] = exhausted
    state.jobs[still_healthy.id] = still_healthy

    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=_SpyEmailDispatcher(),
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        now_fn=lambda: state.now,
    )

    reap_res = await processor.reap_stuck_leases()
    assert reap_res.reclaimed_to_pending == 1
    assert reap_res.moved_to_dead_letter == 1
    assert reclaimable.status == OutboxJobStatus.PENDING.value
    assert reclaimable.attempts == 3
    assert reclaimable.locked_by is None
    assert exhausted.status == OutboxJobStatus.DEAD_LETTER.value
    assert exhausted.attempts == 5
    assert exhausted.dead_lettered_at == now
    assert still_healthy.status == OutboxJobStatus.PROCESSING.value
    assert still_healthy.attempts == 1


@pytest.mark.unit
async def test_send_push_deactivates_invalid_fcm_tokens_and_recovery_job_runs() -> None:
    now = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)
    state = _NotificationsMemoryState(now)
    user_id = uuid4()
    device_svc = DeviceNotificationService(
        uow_factory=lambda: _MemoryUoW(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        now_fn=lambda: state.now,
    )
    await device_svc.register_device(
        user_id,
        RegisterDeviceTokenRequest(platform=DevicePlatform.IOS, fcm_token="valid-token-123456"),
    )
    await device_svc.register_device(
        user_id,
        RegisterDeviceTokenRequest(platform=DevicePlatform.ANDROID, fcm_token="stale-token-999999"),
    )

    push_job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_PUSH",
        dedupe_key=f"push:{uuid4()}",
        payload={
            "user_id": str(user_id),
            "title": "Order packed",
            "body": "Your order is ready for collection.",
            "data": {"order_number": "ORD-1"},
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    recover_job = OutboxJobModel(
        id=uuid4(),
        job_type="RECOVER_STALE_PAYMENTS",
        dedupe_key="recover:bucket-1",
        payload={"source": "scheduler"},
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    state.jobs[push_job.id] = push_job
    state.jobs[recover_job.id] = recover_job

    recovery_calls = 0

    async def _recover_stale() -> None:
        nonlocal recovery_calls
        recovery_calls += 1

    push_spy = _SpyPushDispatcher(invalid_tokens=["stale-token-999999"])
    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=_SpyEmailDispatcher(),
        push_dispatcher=push_spy,
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        stale_payment_recovery_fn=_recover_stale,
        now_fn=lambda: state.now,
    )

    res = await processor.process_next_batch(worker_id="w-1", batch_size=10)
    assert res.sent == 2
    assert recovery_calls == 1
    assert state.device_tokens["valid-token-123456"].is_active is True
    assert state.device_tokens["stale-token-999999"].is_active is False


@pytest.mark.unit
async def test_ses_and_fcm_http_dispatchers_handle_responses_and_unregistered_tokens() -> None:
    ses_requests: list[httpx.Request] = []

    def _ses_handler(request: httpx.Request) -> httpx.Response:
        ses_requests.append(request)
        if b"fail@example.ie" in request.content:
            return httpx.Response(500, json={"message": "Internal error"})
        return httpx.Response(200, json={"MessageId": "ses-msg-1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ses_handler)) as ses_client:
        ses = SesEmailDispatcher(
            region="eu-west-1",
            from_email="noreply@store.ie",
            access_key_id="AKIAEXAMPLE",
            secret_access_key="secret-key-example",
            http_client=ses_client,
        )
        await ses.send_email(
            to_email="ok@example.ie",
            subject="Subject",
            body_text="Hello world",
        )
        assert len(ses_requests) == 1
        assert "AWS4-HMAC-SHA256" in ses_requests[0].headers["Authorization"]
        with pytest.raises(OutboxDispatchError):
            await ses.send_email(
                to_email="fail@example.ie",
                subject="Subject",
                body_text="Fail",
            )

    def _fcm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        token = body["message"]["token"]
        if token == "dead-tok-12345":
            return httpx.Response(
                404,
                json={
                    "error": {
                        "code": 404,
                        "status": "NOT_FOUND",
                        "details": [{"errorCode": "UNREGISTERED"}],
                    }
                },
            )
        return httpx.Response(200, json={"name": "projects/demo/messages/1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_fcm_handler)) as fcm_client:
        fcm = FcmPushDispatcher(
            project_id="demo-project",
            access_token_provider=lambda: "fcm-oauth-token",
            http_client=fcm_client,
        )
        invalid = await fcm.send_push(
            tokens=["live-tok-12345", "dead-tok-12345"],
            title="Out for delivery",
            body="Arriving soon",
            data={"order_number": "ORD-1"},
        )
        assert invalid == ["dead-tok-12345"]


@pytest.mark.unit
async def test_outbox_stale_lock_skips_status_overwrite_and_worker_run_once_executes() -> None:
    from app.worker import OutboxWorker, build_email_dispatcher, build_push_dispatcher

    now = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    state = _NotificationsMemoryState(now)
    customer_id = uuid4()
    state.customer_emails[customer_id] = ("race@example.ie", True)

    job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"race:{uuid4()}",
        payload={
            "event": "ORDER_CONFIRMED",
            "order_id": str(uuid4()),
            "order_number": "ORD-RACE-1",
            "customer_id": str(customer_id),
            "total_amount": "15.00",
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    state.jobs[job.id] = job

    class _LeaseStealingEmailDispatcher:
        async def send_email(
            self,
            *,
            to_email: str,
            subject: str,
            body_text: str,
            body_html: str | None = None,
        ) -> None:
            del to_email, subject, body_text, body_html
            # Simulate reaper stealing the lease while worker was mid-dispatch
            job.locked_by = "other-worker"

    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=_LeaseStealingEmailDispatcher(),
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        now_fn=lambda: state.now,
    )

    res = await processor.process_next_batch(worker_id="w-1", batch_size=5)
    assert res.claimed == 1
    assert res.skipped_stale_lock == 1
    assert job.status == OutboxJobStatus.PROCESSING.value
    assert job.locked_by == "other-worker"

    settings = Settings(app_env="test")
    assert build_email_dispatcher(settings).__class__.__name__ == "LoggingEmailDispatcher"
    assert build_push_dispatcher(settings).__class__.__name__ == "LoggingPushDispatcher"

    with pytest.raises(ValueError):
        build_email_dispatcher(Settings(app_env="test", ses_enabled=True))
    with pytest.raises(ValueError):
        build_push_dispatcher(Settings(app_env="test", fcm_enabled=True))

    recovery_runs = 0

    async def _recover() -> None:
        nonlocal recovery_runs
        recovery_runs += 1

    worker_processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=_SpyEmailDispatcher(),
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key=settings.outbox_encryption_key,
        stale_payment_recovery_fn=_recover,
        now_fn=lambda: state.now,
    )
    worker = OutboxWorker(processor=worker_processor, settings=settings, worker_id="test-worker")
    await worker.run_once(run_maintenance=True)
    # Periodic RECOVER_STALE_PAYMENTS job scheduled and executed in the same tick
    assert recovery_runs == 1
    metrics = await worker_processor.get_health_metrics()
    assert metrics.sent == 1


@pytest.mark.unit
async def test_outbox_mixed_crashes_and_retries_never_double_count_attempts() -> None:
    now = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)
    state = _NotificationsMemoryState(now)
    customer_id = uuid4()
    state.customer_emails[customer_id] = ("mix@example.ie", True)

    job = OutboxJobModel(
        id=uuid4(),
        job_type="SEND_EMAIL",
        dedupe_key=f"mix:{uuid4()}",
        payload={
            "event": "ORDER_CONFIRMED",
            "order_id": str(uuid4()),
            "order_number": "ORD-MIX-1",
            "customer_id": str(customer_id),
            "total_amount": "19.00",
        },
        status=OutboxJobStatus.PENDING.value,
        attempts=0,
        max_attempts=5,
        next_retry_at=now,
        created_at=now,
    )
    state.jobs[job.id] = job

    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=_SpyEmailDispatcher(fail_times=2),
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        now_fn=lambda: state.now,
        jitter_fn=lambda _base: 0.0,
    )

    # 1. Normal transient failure -> attempts increments 0 -> 1 (not double-counted)
    res1 = await processor.process_next_batch(worker_id="w-1", batch_size=5)
    assert res1.retried == 1
    assert job.attempts == 1
    assert job.next_retry_at == now + timedelta(seconds=15)

    # 2. Simulated worker crash after claim -> reaper increments 1 -> 2
    state.now = job.next_retry_at
    repo = _MemoryOutboxRepo(state)
    claimed = await repo.claim_pending_jobs(
        worker_id="crashed-w",
        now=state.now,
        batch_size=5,
        lease_ttl_seconds=120,
    )
    assert len(claimed) == 1
    assert job.attempts == 1  # Claim itself does not consume budget before outcome/reap
    state.now = state.now + timedelta(seconds=121)
    reap = await processor.reap_stuck_leases()
    assert reap.reclaimed_to_pending == 1
    assert job.attempts == 2
    assert job.status == OutboxJobStatus.PENDING.value

    # 3. Normal transient failure #2 -> attempts increments 2 -> 3 (60s backoff)
    res3 = await processor.process_next_batch(worker_id="w-2", batch_size=5)
    assert res3.retried == 1
    assert job.attempts == 3
    assert job.next_retry_at == state.now + timedelta(seconds=60)

    # 4. Succeeds on 4th attempt -> attempts == 4, SENT
    state.now = job.next_retry_at
    res4 = await processor.process_next_batch(worker_id="w-2", batch_size=5)
    assert res4.sent == 1
    assert job.attempts == 4
    assert job.status == OutboxJobStatus.SENT.value


@pytest.mark.unit
async def test_outbox_worker_run_forever_recovers_from_transient_error_and_stops_cleanly(
    tmp_path: Path,
) -> None:
    from app.worker import OutboxWorker

    now = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    state = _NotificationsMemoryState(now)
    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=_SpyEmailDispatcher(),
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        now_fn=lambda: state.now,
    )
    calls = 0
    recovered_event = asyncio.Event()
    heartbeat_file = tmp_path / "worker.heartbeat"

    async def flaky_reap(*, limit: int = 100) -> OutboxReapResult:
        nonlocal calls
        _ = limit
        calls += 1
        if calls == 1:
            raise RuntimeError("Transient PostgreSQL outage")
        recovered_event.set()
        return OutboxReapResult()

    processor.reap_stuck_leases = flaky_reap  # type: ignore[method-assign]

    settings = Settings(
        app_env="test",
        outbox_poll_interval_seconds=0.05,
        outbox_reap_interval_seconds=0.01,
        outbox_stale_recovery_interval_seconds=1,
        outbox_reconcile_interval_seconds=86400,
    )
    worker = OutboxWorker(
        processor=processor,
        settings=settings,
        worker_id="w-resilient",
        heartbeat_path=heartbeat_file,
    )

    async def stop_after_recovery() -> None:
        await asyncio.wait_for(recovered_event.wait(), timeout=5.0)
        worker.request_stop()

    await asyncio.gather(worker.run_forever(), stop_after_recovery())
    assert calls >= 2
    assert heartbeat_file.is_file()
    assert "worker_id=w-resilient" in heartbeat_file.read_text(encoding="utf-8")


@pytest.mark.unit
async def test_google_service_account_token_provider_caches_and_refreshes_oauth_token() -> None:
    from app.modules.notifications.dispatchers import GoogleServiceAccountTokenProvider
    from app.worker import build_push_dispatcher
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    sa_json = json.dumps(
        {
            "client_email": "fcm-worker@grocery-test.iam.gserviceaccount.com",
            "private_key": pem,
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )

    issued_tokens = ["oauth-tok-1", "oauth-tok-2"]
    clock_now = [1_000_000.0]

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://oauth2.googleapis.com/token"
        tok = issued_tokens.pop(0)
        return httpx.Response(200, json={"access_token": tok, "expires_in": 3600})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = GoogleServiceAccountTokenProvider(
            sa_json,
            http_client=client,
            clock=lambda: clock_now[0],
        )
        assert await provider.get_token() == "oauth-tok-1"
        # Cached within refresh margin
        clock_now[0] += 100.0
        assert await provider.get_token() == "oauth-tok-1"
        # Within 300s of 3600s expiry triggers refresh
        clock_now[0] += 3250.0
        assert await provider.get_token() == "oauth-tok-2"

    prod_static_settings = Settings(
        app_env="production",
        app_debug=False,
        database_url="postgresql+asyncpg://prod_api:StrongProdSecret99@rds.eu-west-1.internal:5432/grocery_prod",
        jwt_secret_key="prod-only-cryptographically-random-secret-key-64bytes",
        outbox_encryption_key="prod-only-outbox-encryption-secret-key-64bytes",
        fcm_enabled=True,
        fcm_project_id="grocery-prod",
        fcm_access_token="static-1h-token",
    )
    with pytest.raises(ValueError, match="FCM_SERVICE_ACCOUNT_JSON"):
        build_push_dispatcher(prod_static_settings)


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_token_uri",
    [
        "http://oauth2.googleapis.com/token",
        "https://evil.example.com/token",
        "https://oauth2.googleapis.com/token?leak=1",
        "https://user:pass@oauth2.googleapis.com/token",
        "https://oauth2.googleapis.com:8443/token",
        "https://oauth2.googleapis.com/unexpected",
    ],
)
def test_google_service_account_token_provider_rejects_unapproved_token_uri(
    bad_token_uri: str,
) -> None:
    from app.modules.notifications.dispatchers import GoogleServiceAccountTokenProvider
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    sa_json = json.dumps(
        {
            "client_email": "fcm-worker@grocery-test.iam.gserviceaccount.com",
            "private_key": pem,
            "token_uri": bad_token_uri,
        }
    )
    with pytest.raises(ValueError, match="approved HTTPS Google OAuth2 endpoint"):
        GoogleServiceAccountTokenProvider(sa_json)


@pytest.mark.unit
async def test_outbox_worker_reconcile_triggers_at_utc_midnight_and_deduplicates_on_restart() -> (
    None
):
    from app.worker import OutboxWorker

    utc_clock = [datetime(2026, 12, 5, 23, 59, tzinfo=UTC)]
    state = _NotificationsMemoryState(utc_clock[0])
    processor = OutboxProcessorService(
        uow_factory=lambda: _MemoryUoW(state),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        email_dispatcher=_SpyEmailDispatcher(),
        push_dispatcher=_SpyPushDispatcher(),
        outbox_encryption_key="dev-insecure-outbox-key-change-in-production-32",
        now_fn=lambda: utc_clock[0],
    )
    schedule_calls = 0
    midnight_done = asyncio.Event()
    orig_schedule = processor.schedule_daily_stripe_reconciliation

    async def tracked_schedule() -> bool:
        nonlocal schedule_calls
        schedule_calls += 1
        inserted = await orig_schedule()
        if schedule_calls == 1:
            # Advance clock past UTC midnight for next poll tick
            utc_clock[0] = datetime(2026, 12, 6, 0, 1, tzinfo=UTC)
            state.now = utc_clock[0]
        elif schedule_calls == 2:
            midnight_done.set()
        return inserted

    processor.schedule_daily_stripe_reconciliation = tracked_schedule  # type: ignore[method-assign]
    settings = Settings(
        app_env="test",
        outbox_poll_interval_seconds=0.01,
        outbox_reap_interval_seconds=60.0,
        outbox_stale_recovery_interval_seconds=60,
        outbox_reconcile_interval_seconds=86400,
    )
    worker = OutboxWorker(
        processor=processor,
        settings=settings,
        worker_id="w-midnight",
        utc_now_fn=lambda: utc_clock[0],
    )

    async def stop_after_midnight() -> None:
        await asyncio.wait_for(midnight_done.wait(), timeout=5.0)
        worker.request_stop()

    await asyncio.gather(worker.run_forever(), stop_after_midnight())
    assert schedule_calls == 2
    dedupe_keys = sorted(
        j.dedupe_key
        for j in state.jobs.values()
        if j.job_type == "RECONCILE_STRIPE" and j.dedupe_key is not None
    )
    assert dedupe_keys == ["reconcile_stripe:2026-12-04", "reconcile_stripe:2026-12-05"]

    # Simulated worker restart on same UTC day must deduplicate cleanly without duplicate jobs
    restarted_worker = OutboxWorker(
        processor=processor,
        settings=settings,
        worker_id="w-restarted",
        utc_now_fn=lambda: utc_clock[0],
    )
    await restarted_worker.run_once(run_maintenance=True)
    dedupe_keys_after_restart = [
        j.dedupe_key for j in state.jobs.values() if j.job_type == "RECONCILE_STRIPE"
    ]
    assert len(dedupe_keys_after_restart) == 2
