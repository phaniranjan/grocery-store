import asyncio
import logging
import random
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.core.logging import bind_correlation_context, is_safe_correlation_id
from app.core.uow import UnitOfWork
from app.modules.audit.models import AuditLogModel, normalize_ip_for_inet
from app.modules.notifications.dispatchers import (
    EmailDispatcher,
    OutboxDispatchError,
    PushDispatcher,
    render_outbox_email,
)
from app.modules.notifications.models import (
    CustomerNotificationPreferenceModel,
    DeliveryAttemptStatus,
    MarketingConsentHistoryModel,
    NotificationCategory,
    NotificationChannel,
    NotificationDeliveryAttemptModel,
    NotificationModel,
    NotificationStatus,
    OutboxJobModel,
)
from app.modules.notifications.repository import (
    CustomerNotificationRepository,
    DeviceTokenRepository,
    OutboxWorkerRepository,
    SqlAlchemyCustomerNotificationRepository,
    SqlAlchemyDeviceTokenRepository,
    SqlAlchemyOutboxRepository,
)
from app.modules.notifications.schemas import (
    AdminNotificationAttemptResponse,
    AdminNotificationDetailResponse,
    AdminNotificationListResponse,
    AdminNotificationRetryResponse,
    AdminNotificationSummaryResponse,
    CustomerNotificationHistoryResponse,
    CustomerNotificationItemResponse,
    DeviceTokenResponse,
    MarketingConsentActionRequest,
    MarketingConsentHistoryItemResponse,
    NotificationPreferencesResponse,
    OutboxHealthMetrics,
    OutboxJobStatus,
    OutboxJobType,
    OutboxReapResult,
    OutboxTickResult,
    RegisterDeviceTokenRequest,
    UpdateNotificationPreferencesRequest,
)

logger = logging.getLogger(__name__)

_MAX_JITTER_SECONDS = 5.0
_EMAIL_IN_TEXT_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def calculate_retry_delay_seconds(
    attempts: int,
    *,
    base_seconds: float = 15.0,
    jitter_seconds: float | None = None,
) -> timedelta:
    """Compute exponential backoff delay: 15s * 2^(attempts - 1) + bounded jitter."""
    exponent = max(0, attempts - 1)
    base_delay = base_seconds * (2**exponent)
    if jitter_seconds is None:
        max_jitter = min(_MAX_JITTER_SECONDS, 0.2 * base_delay)
        jitter = random.uniform(0.0, max_jitter)
    else:
        jitter = max(0.0, jitter_seconds)
    return timedelta(seconds=base_delay + jitter)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _extract_email_domain(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    domain = email.partition("@")[2].strip().lower()
    return domain[:120] if domain else None


def _sanitize_error_message(raw: str, *, recipient: str | None = None) -> str:
    """Normalize whitespace, redact email addresses, and bound length before DB persistence."""
    cleaned = " ".join(raw.split())
    if recipient:
        cleaned = cleaned.replace(recipient, "[REDACTED_EMAIL]")
    cleaned = _EMAIL_IN_TEXT_RE.sub("[REDACTED_EMAIL]", cleaned)
    return cleaned[:1000]


def _to_preferences_response(
    pref: CustomerNotificationPreferenceModel,
    history: list[MarketingConsentHistoryModel],
) -> NotificationPreferencesResponse:
    return NotificationPreferencesResponse(
        customer_id=pref.customer_id,
        transactional_email_enabled=pref.transactional_email_enabled,
        marketing_email_consent=pref.marketing_email_consent,
        marketing_consent_granted_at=pref.marketing_consent_granted_at,
        marketing_consent_withdrawn_at=pref.marketing_consent_withdrawn_at,
        marketing_consent_source=pref.marketing_consent_source,
        push_notifications_supported=False,
        updated_at=pref.updated_at,
        consent_history=[
            MarketingConsentHistoryItemResponse.model_validate(item) for item in history
        ],
    )


def _to_admin_summary(row: NotificationModel) -> AdminNotificationSummaryResponse:
    return AdminNotificationSummaryResponse(
        id=row.id,
        customer_id=row.customer_id,
        outbox_job_id=row.outbox_job_id,
        category=NotificationCategory(row.category),
        channel=NotificationChannel(row.channel),
        event_type=row.event_type,
        order_id=row.order_id,
        order_number=row.order_number,
        recipient_domain=row.recipient_domain,
        subject=row.subject,
        status=NotificationStatus(row.status),
        skip_reason=row.skip_reason,
        attempts=row.attempts,
        last_error=row.last_error,
        sent_at=row.sent_at,
        failed_at=row.failed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
        can_retry=row.status
        in (NotificationStatus.FAILED.value, NotificationStatus.DEAD_LETTER.value),
    )


class DeviceNotificationService:
    """Application service for registering and deregistering FCM device tokens."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        device_repo_factory: Callable[[AsyncSession], DeviceTokenRepository] = (
            SqlAlchemyDeviceTokenRepository
        ),
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._device_repo_factory = device_repo_factory
        self._now_fn = now_fn

    async def register_device(
        self,
        user_id: UUID,
        payload: RegisterDeviceTokenRequest,
    ) -> DeviceTokenResponse:
        """Upsert an active FCM device token for the authenticated user."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._device_repo_factory(uow.session)
            record = await repo.upsert_token(
                user_id=user_id,
                platform=payload.platform.value,
                fcm_token=payload.fcm_token,
                now=now,
            )
            await uow.commit()
            return DeviceTokenResponse.model_validate(record)

    async def deregister_device(self, user_id: UUID, fcm_token: str) -> None:
        """Deactivate a device token belonging to the authenticated user (IDOR-safe)."""
        cleaned = fcm_token.strip()
        if not cleaned:
            return
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._device_repo_factory(uow.session)
            await repo.deactivate_user_token(user_id=user_id, fcm_token=cleaned, now=now)
            await uow.commit()


class CustomerNotificationService:
    """Customer notification preferences, consent audit history, and Store Manager operations."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        repo_factory: Callable[
            [AsyncSession], CustomerNotificationRepository
        ] = SqlAlchemyCustomerNotificationRepository,
        now_fn: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._uow_factory = uow_factory
        self._repo_factory = repo_factory
        self._now_fn = now_fn

    async def get_customer_preferences(self, user_id: UUID) -> NotificationPreferencesResponse:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )
            pref = await repo.ensure_preference(
                profile.id,
                now=now,
                default_marketing_consent=bool(profile.marketing_opt_in),
            )
            history = await repo.list_consent_history(profile.id, limit=25)
            await uow.commit()
            return _to_preferences_response(pref, history)

    async def update_customer_preferences(
        self,
        user_id: UUID,
        payload: UpdateNotificationPreferencesRequest,
        *,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> NotificationPreferencesResponse:
        return await self._apply_preference_update(
            user_id=user_id,
            transactional_email_enabled=payload.transactional_email_enabled,
            marketing_email_consent=payload.marketing_email_consent,
            source=payload.consent_source or "NOTIFICATIONS_PAGE",
            ip_address=ip_address,
            request_id=request_id,
        )

    async def record_marketing_consent(
        self,
        user_id: UUID,
        payload: MarketingConsentActionRequest,
        *,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> NotificationPreferencesResponse:
        return await self._apply_preference_update(
            user_id=user_id,
            transactional_email_enabled=None,
            marketing_email_consent=payload.consent_granted,
            source=payload.source,
            ip_address=ip_address,
            request_id=request_id,
        )

    async def _apply_preference_update(
        self,
        *,
        user_id: UUID,
        transactional_email_enabled: bool | None,
        marketing_email_consent: bool | None,
        source: str,
        ip_address: str | None,
        request_id: str | None,
    ) -> NotificationPreferencesResponse:
        now = self._now_fn()
        cleaned_ip = normalize_ip_for_inet(ip_address)
        cleaned_req_id = request_id[:64] if request_id else None

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id, for_update=True)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )

            pref = await repo.ensure_preference(
                profile.id,
                now=now,
                default_marketing_consent=bool(profile.marketing_opt_in),
                for_update=True,
            )
            before_state = {
                "transactional_email_enabled": pref.transactional_email_enabled,
                "marketing_email_consent": pref.marketing_email_consent,
                "marketing_consent_source": pref.marketing_consent_source,
            }

            if transactional_email_enabled is not None:
                pref.transactional_email_enabled = transactional_email_enabled

            consent_changed = (
                marketing_email_consent is not None
                and pref.marketing_email_consent != marketing_email_consent
            )
            if consent_changed:
                assert marketing_email_consent is not None
                pref.marketing_email_consent = marketing_email_consent
                profile.marketing_opt_in = marketing_email_consent
                profile.updated_at = now
                if marketing_email_consent:
                    pref.marketing_consent_granted_at = now
                else:
                    pref.marketing_consent_withdrawn_at = now
                pref.marketing_consent_source = source
                await repo.add_consent_history(
                    MarketingConsentHistoryModel(
                        id=uuid4(),
                        customer_id=profile.id,
                        consent_granted=marketing_email_consent,
                        source=source,
                        actor_user_id=user_id,
                        ip_address=cleaned_ip,
                        request_id=cleaned_req_id,
                        recorded_at=now,
                    )
                )

            after_state = {
                "transactional_email_enabled": pref.transactional_email_enabled,
                "marketing_email_consent": pref.marketing_email_consent,
                "marketing_consent_source": pref.marketing_consent_source,
            }

            if before_state != after_state:
                pref.updated_at = now
                await repo.add_audit_log(
                    AuditLogModel(
                        id=uuid4(),
                        actor_user_id=user_id,
                        actor_role="CUSTOMER",
                        action=(
                            "MARKETING_CONSENT_UPDATED"
                            if consent_changed
                            else "NOTIFICATION_PREFERENCES_UPDATED"
                        ),
                        entity_type="customer_notification_preference",
                        entity_id=pref.id,
                        before_state=before_state,
                        after_state=after_state,
                        ip_address=cleaned_ip,
                        request_id=cleaned_req_id,
                        created_at=now,
                    )
                )

            history = await repo.list_consent_history(profile.id, limit=25)
            await uow.commit()
            return _to_preferences_response(pref, history)

    async def list_customer_notifications(
        self,
        user_id: UUID,
        *,
        category: NotificationCategory | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> CustomerNotificationHistoryResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_user_id(user_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )
            rows, total = await repo.list_notifications_for_customer(
                profile.id,
                category=category.value if category is not None else None,
                limit=limit,
                offset=offset,
            )
            await uow.commit()
            return CustomerNotificationHistoryResponse(
                items=[CustomerNotificationItemResponse.model_validate(row) for row in rows],
                total=total,
                limit=limit,
                offset=offset,
            )

    async def enqueue_marketing_notification(
        self,
        *,
        customer_id: UUID,
        event_type: str,
        campaign_key: str,
        subject: str,
        body: str,
    ) -> bool:
        """Enqueue a consent-gated MARKETING email into the transactional outbox."""
        now = self._now_fn()
        clean_campaign = campaign_key.strip()[:80]
        dedupe_key = f"marketing:{event_type.lower()}:{clean_campaign}:{customer_id}"[:160]
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            profile = await repo.get_customer_profile_by_id(customer_id)
            if profile is None or profile.anonymized_at is not None:
                raise NotFoundError(
                    "Customer profile not found.", code="CUSTOMER_PROFILE_NOT_FOUND"
                )
            pref = await repo.ensure_preference(
                profile.id,
                now=now,
                default_marketing_consent=bool(profile.marketing_opt_in),
            )
            if not (pref.marketing_email_consent and profile.marketing_opt_in):
                await uow.commit()
                return False

            inserted = await repo.enqueue_outbox_job(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=dedupe_key,
                    payload={
                        "category": NotificationCategory.MARKETING.value,
                        "event": event_type,
                        "customer_id": str(customer_id),
                        "campaign_key": clean_campaign,
                        "subject": subject[:200],
                        "body": body,
                    },
                    next_retry_at=now,
                    status="PENDING",
                    attempts=0,
                    max_attempts=5,
                    created_at=now,
                )
            )
            await uow.commit()
            return inserted

    async def list_admin_notifications(
        self,
        *,
        status: NotificationStatus | None = None,
        category: NotificationCategory | None = None,
        event_type: str | None = None,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> AdminNotificationListResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            rows, total, counts = await repo.list_admin_notifications(
                status=status.value if status is not None else None,
                category=category.value if category is not None else None,
                event_type=event_type.strip().upper() if event_type else None,
                order_id=order_id,
                customer_id=customer_id,
                limit=limit,
                offset=offset,
            )
            await uow.commit()
            return AdminNotificationListResponse(
                items=[_to_admin_summary(row) for row in rows],
                total=total,
                limit=limit,
                offset=offset,
                pending_count=counts.get("PENDING", 0),
                sent_count=counts.get("SENT", 0),
                failed_count=counts.get("FAILED", 0),
                dead_letter_count=counts.get("DEAD_LETTER", 0),
                skipped_count=counts.get("SKIPPED", 0),
            )

    async def get_admin_notification_detail(
        self, notification_id: UUID
    ) -> AdminNotificationDetailResponse:
        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            row = await repo.get_notification_by_id(notification_id)
            if row is None:
                raise NotFoundError("Notification not found.", code="NOTIFICATION_NOT_FOUND")
            attempts = await repo.list_delivery_attempts(row.id)
            outbox_job = (
                await repo.get_outbox_job_by_id(row.outbox_job_id)
                if row.outbox_job_id is not None
                else None
            )
            await uow.commit()
            return _to_admin_detail(row, attempts, outbox_job)

    async def retry_admin_notification(
        self,
        notification_id: UUID,
        *,
        actor_user_id: UUID,
        actor_role: str,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> AdminNotificationRetryResponse:
        now = self._now_fn()
        cleaned_ip = normalize_ip_for_inet(ip_address)
        cleaned_req_id = request_id[:64] if request_id else None

        async with self._uow_factory() as uow:
            repo = self._repo_factory(uow.session)
            notif = await repo.get_notification_by_id(notification_id, for_update=True)
            if notif is None:
                raise NotFoundError("Notification not found.", code="NOTIFICATION_NOT_FOUND")
            if notif.status not in (
                NotificationStatus.FAILED.value,
                NotificationStatus.DEAD_LETTER.value,
            ):
                raise ConflictError(
                    f"Notification in status '{notif.status}' cannot be retried.",
                    code="NOTIFICATION_NOT_RETRYABLE",
                )

            outbox_job = (
                await repo.get_outbox_job_by_id(notif.outbox_job_id, for_update=True)
                if notif.outbox_job_id is not None
                else None
            )
            before_state = {
                "notification_status": notif.status,
                "outbox_status": outbox_job.status if outbox_job is not None else None,
                "outbox_attempts": outbox_job.attempts if outbox_job is not None else None,
            }

            if outbox_job is not None:
                outbox_job.status = OutboxJobStatus.PENDING.value
                outbox_job.locked_by = None
                outbox_job.locked_at = None
                outbox_job.lease_expires_at = None
                outbox_job.dead_lettered_at = None
                outbox_job.next_retry_at = now
                if outbox_job.attempts >= outbox_job.max_attempts:
                    outbox_job.max_attempts = outbox_job.attempts + 5
            else:
                fresh_job = OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=f"manual_retry:{notif.id}:{int(now.timestamp())}"[:160],
                    payload={
                        "category": notif.category,
                        "event": notif.event_type,
                        "customer_id": str(notif.customer_id) if notif.customer_id else None,
                        "user_id": str(notif.user_id) if notif.user_id else None,
                        "order_id": str(notif.order_id) if notif.order_id else None,
                        "order_number": notif.order_number,
                        "subject": notif.subject,
                        "body": notif.summary,
                    },
                    status=OutboxJobStatus.PENDING.value,
                    attempts=0,
                    max_attempts=5,
                    next_retry_at=now,
                    created_at=now,
                )
                await repo.enqueue_outbox_job(fresh_job)
                notif.outbox_job_id = fresh_job.id
                outbox_job = fresh_job

            notif.status = NotificationStatus.PENDING.value
            notif.updated_at = now
            attempts = await repo.list_delivery_attempts(notif.id)

            await repo.add_audit_log(
                AuditLogModel(
                    id=uuid4(),
                    actor_user_id=actor_user_id,
                    actor_role=actor_role,
                    action="NOTIFICATION_MANUAL_RETRY",
                    entity_type="notification",
                    entity_id=notif.id,
                    before_state=before_state,
                    after_state={
                        "notification_status": notif.status,
                        "outbox_job_id": str(outbox_job.id),
                        "outbox_status": outbox_job.status,
                    },
                    ip_address=cleaned_ip,
                    request_id=cleaned_req_id,
                    created_at=now,
                )
            )
            detail = _to_admin_detail(notif, attempts, outbox_job)
            await uow.commit()
            return AdminNotificationRetryResponse(notification=detail, requeued=True)


def _to_admin_detail(
    row: NotificationModel,
    attempts: list[NotificationDeliveryAttemptModel],
    outbox_job: OutboxJobModel | None,
) -> AdminNotificationDetailResponse:
    summary = _to_admin_summary(row)
    return AdminNotificationDetailResponse(
        **summary.model_dump(),
        summary=row.summary,
        delivery_attempts=[AdminNotificationAttemptResponse.model_validate(a) for a in attempts],
        outbox_status=OutboxJobStatus(outbox_job.status) if outbox_job is not None else None,
        outbox_attempts=outbox_job.attempts if outbox_job is not None else None,
        outbox_max_attempts=outbox_job.max_attempts if outbox_job is not None else None,
        outbox_next_retry_at=outbox_job.next_retry_at if outbox_job is not None else None,
    )


class OutboxProcessorService:
    """Reliable transactional outbox worker service with leases, retries, DLQ, and reaping."""

    def __init__(
        self,
        *,
        uow_factory: Callable[[], UnitOfWork],
        email_dispatcher: EmailDispatcher,
        push_dispatcher: PushDispatcher,
        outbox_encryption_key: str,
        outbox_repo_factory: Callable[[AsyncSession], OutboxWorkerRepository] = (
            SqlAlchemyOutboxRepository
        ),
        device_repo_factory: Callable[[AsyncSession], DeviceTokenRepository] = (
            SqlAlchemyDeviceTokenRepository
        ),
        notification_repo_factory: Callable[[AsyncSession], CustomerNotificationRepository]
        | None = None,
        stale_payment_recovery_fn: Callable[[], Awaitable[Any]] | None = None,
        stripe_reconciliation_fn: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        now_fn: Callable[[], datetime] = _utc_now,
        jitter_fn: Callable[[float], float] | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._outbox_repo_factory = outbox_repo_factory
        self._device_repo_factory = device_repo_factory
        self._notification_repo_factory = notification_repo_factory
        self._email_dispatcher = email_dispatcher
        self._push_dispatcher = push_dispatcher
        self._outbox_encryption_key = outbox_encryption_key
        self._stale_payment_recovery_fn = stale_payment_recovery_fn
        self._stripe_reconciliation_fn = stripe_reconciliation_fn
        self._now_fn = now_fn
        self._jitter_fn = jitter_fn

    def _resolve_notification_repo(
        self, session: AsyncSession | None
    ) -> CustomerNotificationRepository | None:
        if self._notification_repo_factory is not None:
            return self._notification_repo_factory(session)  # type: ignore[arg-type]
        if isinstance(session, AsyncSession):
            return SqlAlchemyCustomerNotificationRepository(session)
        return None

    async def process_next_batch(
        self,
        *,
        worker_id: str,
        batch_size: int = 10,
        lease_ttl_seconds: int = 120,
        execution_timeout_seconds: float = 30.0,
        stop_event: asyncio.Event | None = None,
    ) -> OutboxTickResult:
        """Claim a batch of due outbox jobs with SKIP LOCKED and dispatch them safely."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            claimed_jobs = await repo.claim_pending_jobs(
                worker_id=worker_id,
                now=now,
                batch_size=batch_size,
                lease_ttl_seconds=lease_ttl_seconds,
            )
            await uow.commit()

        if not claimed_jobs:
            return OutboxTickResult()

        sent = 0
        retried = 0
        dead_lettered = 0
        skipped_stale_lock = 0

        for job in claimed_jobs:
            if stop_event is not None and stop_event.is_set():
                logger.info(
                    "outbox.batch.interrupted_for_shutdown",
                    extra={"worker_id": worker_id, "job_id": str(job.id)},
                )
                break
            raw_corr = job.payload.get("correlation_id") if isinstance(job.payload, dict) else None
            job_corr = (
                raw_corr
                if isinstance(raw_corr, str) and is_safe_correlation_id(raw_corr)
                else f"outbox-job:{job.id}"
            )
            with bind_correlation_context(job_corr, operation=f"outbox.{job.job_type.lower()}"):
                try:
                    await asyncio.wait_for(
                        self._execute_job(job),
                        timeout=execution_timeout_seconds,
                    )
                except TimeoutError:
                    err_msg = f"Outbox job execution timed out after {execution_timeout_seconds}s."
                    await self._sync_notification_failure_on_timeout(job, error_message=err_msg)
                    outcome = await self._record_failure(
                        job,
                        worker_id=worker_id,
                        error_message=err_msg,
                    )
                except OutboxDispatchError as exc:
                    outcome = await self._record_failure(
                        job,
                        worker_id=worker_id,
                        error_message=_sanitize_error_message(str(exc)),
                    )
                except Exception as exc:  # pragma: no cover - defensive fallback
                    logger.exception(
                        "outbox.job.unexpected_error",
                        extra={"job_id": str(job.id), "error_type": type(exc).__name__},
                    )
                    outcome = await self._record_failure(
                        job,
                        worker_id=worker_id,
                        error_message=_sanitize_error_message(f"Unexpected error: {exc}"),
                    )
                else:
                    outcome = await self._record_success(job.id, worker_id=worker_id)

            if outcome == "SENT":
                sent += 1
            elif outcome == "RETRIED":
                retried += 1
            elif outcome == "DEAD_LETTER":
                dead_lettered += 1
            else:
                skipped_stale_lock += 1

        return OutboxTickResult(
            claimed=len(claimed_jobs),
            sent=sent,
            retried=retried,
            dead_lettered=dead_lettered,
            skipped_stale_lock=skipped_stale_lock,
        )

    async def reap_stuck_leases(self, *, limit: int = 100) -> OutboxReapResult:
        """Reclaim PROCESSING jobs whose leases have expired (or move exhausted jobs to DLQ)."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            result = await repo.reap_expired_leases(now=now, limit=limit)
            await uow.commit()

        if result.reclaimed_to_pending or result.moved_to_dead_letter:
            logger.warning(
                "outbox.leases.reaped",
                extra={
                    "reclaimed_to_pending": result.reclaimed_to_pending,
                    "moved_to_dead_letter": result.moved_to_dead_letter,
                },
            )
        return result

    async def get_health_metrics(self) -> OutboxHealthMetrics:
        """Inspect queue depth, dead letters, and expired-lease count."""
        now = self._now_fn()
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            metrics = await repo.get_health_metrics(now=now)
            await uow.commit()
        if metrics.dead_letter > 0 or metrics.stuck_processing > 0:
            logger.warning(
                "outbox.health.attention_needed",
                extra={
                    "dead_letter": metrics.dead_letter,
                    "stuck_processing": metrics.stuck_processing,
                    "pending": metrics.pending,
                },
            )
        return metrics

    async def schedule_periodic_stale_payment_recovery(
        self,
        *,
        interval_seconds: int = 60,
    ) -> bool:
        """Enqueue a time-bucketed RECOVER_STALE_PAYMENTS job idempotently."""
        now = self._now_fn()
        bucket = int(now.timestamp()) // max(1, interval_seconds)
        job = OutboxJobModel(
            id=uuid4(),
            job_type=OutboxJobType.RECOVER_STALE_PAYMENTS.value,
            dedupe_key=f"recover_stale_payments:{bucket}",
            payload={"scheduled_at": now.isoformat(), "bucket": bucket},
            status=OutboxJobStatus.PENDING.value,
            attempts=0,
            max_attempts=5,
            next_retry_at=now,
            created_at=now,
        )
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            inserted = await repo.enqueue_idempotent(job)
            await uow.commit()
            return inserted

    async def schedule_daily_stripe_reconciliation(self) -> bool:
        """Enqueue an idempotent RECONCILE_STRIPE job for the prior completed UTC day."""
        now = self._now_fn()
        today_midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        period_start = today_midnight - timedelta(days=1)
        period_end = today_midnight
        job = OutboxJobModel(
            id=uuid4(),
            job_type=OutboxJobType.RECONCILE_STRIPE.value,
            dedupe_key=f"reconcile_stripe:{period_start.date().isoformat()}",
            payload={
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
                "scheduled_at": now.isoformat(),
            },
            status=OutboxJobStatus.PENDING.value,
            attempts=0,
            max_attempts=5,
            next_retry_at=now,
            created_at=now,
        )
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            inserted = await repo.enqueue_idempotent(job)
            await uow.commit()
            return inserted

    async def _execute_job(self, job: OutboxJobModel) -> None:
        if job.job_type in (
            OutboxJobType.SEND_EMAIL.value,
            OutboxJobType.EMAIL_PASSWORD_RESET.value,
        ):
            await self._execute_email_job(job)
            return

        if job.job_type == OutboxJobType.SEND_PUSH.value:
            await self._execute_push_job(job)
            return

        if job.job_type == OutboxJobType.RECOVER_STALE_PAYMENTS.value:
            if self._stale_payment_recovery_fn is None:
                raise OutboxDispatchError(
                    "Stale payment recovery handler is not configured.", permanent=True
                )
            await self._stale_payment_recovery_fn()
            return

        if job.job_type == OutboxJobType.RECONCILE_STRIPE.value:
            if self._stripe_reconciliation_fn is None:
                raise OutboxDispatchError(
                    "Stripe reconciliation handler is not configured.", permanent=True
                )
            await self._stripe_reconciliation_fn(dict(job.payload))
            return

        raise OutboxDispatchError(f"Unsupported outbox job_type '{job.job_type}'.", permanent=True)

    async def _execute_email_job(self, job: OutboxJobModel) -> None:
        """Execute one email job using a 3-phase at-least-once dispatch protocol.

        Dispatch authorization cutoff: committing Tx1 after locking ``customer_profiles`` ->
        ``customer_notification_preferences`` authorizes the attempt and releases all database
        locks before the external SES/provider HTTP call. Consent withdrawals committed before
        Tx1 acquires the row lock immediately suppress dispatch (`SKIPPED`); withdrawals after
        Tx1 commit stop future queued jobs/retries, while an already-authorized in-flight
        provider call may complete.

        External delivery semantics: because SES HTTP acceptance and database Tx2 cannot
        participate in one atomic commit, a DB failure or worker crash between SES acceptance
        and Tx2 commit leaves the notification `PENDING` so lease reaping and retry re-attempt
        delivery (**at-least-once** external delivery; once Tx2 commits `SENT`, subsequent
        replays/duplicate workers short-circuit idempotently).
        """
        rendered = render_outbox_email(
            job.job_type,
            job.payload,
            outbox_encryption_key=self._outbox_encryption_key,
        )
        provider_name = str(
            getattr(
                self._email_dispatcher,
                "provider_name",
                type(self._email_dispatcher).__name__.lower(),
            )
        )[:64]

        customer_id = _parse_uuid(job.payload.get("customer_id"))
        user_id = _parse_uuid(job.payload.get("user_id"))
        order_id = _parse_uuid(job.payload.get("order_id"))
        should_persist_notification = customer_id is not None or user_id is not None
        notif_id: UUID | None = None
        recipient: str | None = None

        # Short TX 1 (dispatch authorization cutoff): lock profile -> preference, persist
        # notification intent, evaluate idempotency + consent/deliverable state, and commit
        # BEFORE calling the external email provider so no DB lock is held across network I/O.
        async with self._uow_factory() as uow:
            nrepo = self._resolve_notification_repo(uow.session)
            if nrepo is not None and should_persist_notification:
                now = self._now_fn()
                profile = (
                    await nrepo.get_customer_profile_by_id(customer_id, for_update=True)
                    if customer_id is not None
                    else await nrepo.get_customer_profile_by_user_id(user_id, for_update=True)  # type: ignore[arg-type]
                )
                resolved_customer_id = profile.id if profile is not None else customer_id
                resolved_user_id = profile.user_id if profile is not None else user_id
                explicit_email = job.payload.get("to_email") or job.payload.get("email")
                user_row = (
                    await nrepo.get_user_by_id(resolved_user_id)
                    if resolved_user_id is not None
                    else None
                )
                if isinstance(explicit_email, str) and explicit_email.strip():
                    recipient = explicit_email.strip()
                elif user_row is not None:
                    recipient = str(user_row.email)

                deliverable = bool(
                    recipient
                    and not recipient.endswith("@anonymized.local")
                    and (user_row is None or user_row.is_active)
                    and (profile is None or profile.anonymized_at is None)
                )

                notif_idem = (
                    f"{job.dedupe_key}:EMAIL" if job.dedupe_key else f"outbox:{job.id}:EMAIL"
                )[:200]
                resolved_order_id = (
                    order_id
                    if order_id is not None and await nrepo.order_exists(order_id)
                    else None
                )
                notif = await nrepo.get_or_create_notification_for_outbox(
                    idempotency_key=notif_idem,
                    notification=NotificationModel(
                        id=uuid4(),
                        customer_id=resolved_customer_id,
                        user_id=resolved_user_id,
                        outbox_job_id=job.id,
                        category=rendered.category.value,
                        channel=NotificationChannel.EMAIL.value,
                        event_type=rendered.event_type[:64],
                        idempotency_key=notif_idem,
                        order_id=resolved_order_id,
                        order_number=rendered.order_number,
                        recipient_domain=_extract_email_domain(recipient),
                        subject=rendered.subject[:200],
                        summary=rendered.summary,
                        status=NotificationStatus.PENDING.value,
                        attempts=0,
                        created_at=now,
                        updated_at=now,
                    ),
                )
                if notif.outbox_job_id is None:
                    notif.outbox_job_id = job.id

                # Idempotency guard: never re-send already delivered or skipped messages
                if notif.status in (
                    NotificationStatus.SENT.value,
                    NotificationStatus.SKIPPED.value,
                ):
                    await uow.commit()
                    return

                skip_reason: str | None = None
                if not deliverable:
                    skip_reason = "CUSTOMER_UNDELIVERABLE"
                elif profile is not None:
                    pref = await nrepo.ensure_preference(
                        profile.id,
                        now=now,
                        default_marketing_consent=bool(profile.marketing_opt_in),
                        for_update=True,
                    )
                    if rendered.category == NotificationCategory.MARKETING:
                        if not (pref.marketing_email_consent and profile.marketing_opt_in):
                            skip_reason = "MARKETING_CONSENT_REQUIRED"
                    elif (
                        job.job_type != OutboxJobType.EMAIL_PASSWORD_RESET.value
                        and not pref.transactional_email_enabled
                    ):
                        skip_reason = "TRANSACTIONAL_PREFERENCE_DISABLED"

                if skip_reason is not None:
                    notif.status = NotificationStatus.SKIPPED.value
                    notif.skip_reason = skip_reason
                    notif.updated_at = now
                    await nrepo.add_delivery_attempt(
                        NotificationDeliveryAttemptModel(
                            id=uuid4(),
                            notification_id=notif.id,
                            outbox_job_id=job.id,
                            attempt_number=notif.attempts + 1,
                            provider_name=provider_name,
                            status=DeliveryAttemptStatus.SKIPPED.value,
                            error_message=None,
                            attempted_at=now,
                        )
                    )
                    await uow.commit()
                    logger.info(
                        "outbox.email.skipped",
                        extra={"job_id": str(job.id), "skip_reason": skip_reason},
                    )
                    return

                notif.status = NotificationStatus.PENDING.value
                notif.skip_reason = None
                notif.subject = rendered.subject[:200]
                notif.summary = rendered.summary
                notif.updated_at = now
                notif_id = notif.id
                await uow.commit()
            else:
                await uow.commit()

        if recipient is None:
            recipient = await self._resolve_email_recipient(job.payload)
            if recipient is None:
                logger.info("outbox.email.skipped_undeliverable", extra={"job_id": str(job.id)})
                return

        # Phase 2: External provider call with NO open DB transaction.
        try:
            await self._email_dispatcher.send_email(
                to_email=recipient,
                subject=rendered.subject,
                body_text=rendered.body_text,
                body_html=rendered.body_html,
            )
        except Exception as exc:
            is_permanent = isinstance(exc, OutboxDispatchError) and exc.permanent
            exhausted = is_permanent or (job.attempts + 1 >= job.max_attempts)
            await self._record_notification_outcome(
                notification_id=notif_id,
                outbox_job_id=job.id,
                provider_name=provider_name,
                succeeded=False,
                exhausted=exhausted,
                error_message=_sanitize_error_message(str(exc), recipient=recipient),
            )
            raise

        # Phase 3: Record successful delivery result in a short DB transaction.
        await self._record_notification_outcome(
            notification_id=notif_id,
            outbox_job_id=job.id,
            provider_name=provider_name,
            succeeded=True,
            exhausted=False,
            error_message=None,
        )

    async def _record_notification_outcome(
        self,
        *,
        notification_id: UUID | None,
        outbox_job_id: UUID,
        provider_name: str,
        succeeded: bool,
        exhausted: bool,
        error_message: str | None,
    ) -> None:
        if notification_id is None:
            return
        now = self._now_fn()
        async with self._uow_factory() as uow:
            nrepo = self._resolve_notification_repo(uow.session)
            if nrepo is None:
                await uow.commit()
                return
            notif = await nrepo.get_notification_by_id(notification_id, for_update=True)
            if notif is None:
                await uow.commit()
                return
            next_attempt = notif.attempts + 1
            notif.attempts = next_attempt
            notif.updated_at = now
            if succeeded:
                notif.status = NotificationStatus.SENT.value
                notif.sent_at = now
                notif.last_error = None
                attempt_status = DeliveryAttemptStatus.SUCCEEDED.value
            else:
                notif.status = (
                    NotificationStatus.DEAD_LETTER.value
                    if exhausted
                    else NotificationStatus.FAILED.value
                )
                notif.failed_at = now
                notif.last_error = error_message
                attempt_status = DeliveryAttemptStatus.FAILED.value

            await nrepo.add_delivery_attempt(
                NotificationDeliveryAttemptModel(
                    id=uuid4(),
                    notification_id=notif.id,
                    outbox_job_id=outbox_job_id,
                    attempt_number=next_attempt,
                    provider_name=provider_name,
                    status=attempt_status,
                    error_message=error_message,
                    attempted_at=now,
                )
            )
            await uow.commit()

    async def _sync_notification_failure_on_timeout(
        self, job: OutboxJobModel, *, error_message: str
    ) -> None:
        now = self._now_fn()
        async with self._uow_factory() as uow:
            nrepo = self._resolve_notification_repo(uow.session)
            if nrepo is None:
                await uow.commit()
                return
            notif = await nrepo.get_notification_by_outbox_job_id(job.id, for_update=True)
            if notif is not None and notif.status not in (
                NotificationStatus.SENT.value,
                NotificationStatus.SKIPPED.value,
            ):
                exhausted = job.attempts + 1 >= job.max_attempts
                notif.attempts += 1
                notif.status = (
                    NotificationStatus.DEAD_LETTER.value
                    if exhausted
                    else NotificationStatus.FAILED.value
                )
                notif.failed_at = now
                notif.last_error = _sanitize_error_message(error_message)
                notif.updated_at = now
                await nrepo.add_delivery_attempt(
                    NotificationDeliveryAttemptModel(
                        id=uuid4(),
                        notification_id=notif.id,
                        outbox_job_id=job.id,
                        attempt_number=notif.attempts,
                        provider_name="worker_timeout",
                        status=DeliveryAttemptStatus.FAILED.value,
                        error_message=notif.last_error,
                        attempted_at=now,
                    )
                )
            await uow.commit()

    async def _execute_push_job(self, job: OutboxJobModel) -> None:
        tokens = await self._resolve_active_push_tokens(job.payload)
        if not tokens:
            return
        title = str(job.payload.get("title") or "Store Update")
        body = str(job.payload.get("body") or "")
        raw_data = job.payload.get("data")
        data: dict[str, str] = (
            {str(k): str(v) for k, v in raw_data.items()} if isinstance(raw_data, dict) else {}
        )
        invalid_tokens = await self._push_dispatcher.send_push(
            tokens=tokens,
            title=title,
            body=body,
            data=data,
        )
        if invalid_tokens:
            now = self._now_fn()
            async with self._uow_factory() as uow:
                device_repo = self._device_repo_factory(uow.session)
                await device_repo.deactivate_tokens(invalid_tokens, now=now)
                await uow.commit()

    async def _resolve_email_recipient(self, payload: dict[str, Any]) -> str | None:
        explicit = payload.get("to_email") or payload.get("email")
        if isinstance(explicit, str) and explicit.strip():
            cleaned = explicit.strip()
            if cleaned.endswith("@anonymized.local"):
                return None
            return cleaned

        customer_id = _parse_uuid(payload.get("customer_id"))
        user_id = _parse_uuid(payload.get("user_id"))
        if customer_id is None and user_id is None:
            raise OutboxDispatchError("Email outbox job is missing recipient identifier.")

        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            resolved = (
                await repo.get_customer_email(customer_id)
                if customer_id is not None
                else await repo.get_user_email(user_id)  # type: ignore[arg-type]
            )
            await uow.commit()

        if resolved is None:
            return None
        email, deliverable = resolved
        return email if deliverable else None

    async def _resolve_active_push_tokens(self, payload: dict[str, Any]) -> list[str]:
        explicit = payload.get("fcm_tokens")
        if isinstance(explicit, list) and explicit:
            return [str(t) for t in explicit if isinstance(t, str) and t.strip()]

        user_id = _parse_uuid(payload.get("user_id"))
        customer_id = _parse_uuid(payload.get("customer_id"))
        if user_id is None and customer_id is None:
            return []

        async with self._uow_factory() as uow:
            device_repo = self._device_repo_factory(uow.session)
            rows = (
                await device_repo.list_active_tokens_for_user(user_id)
                if user_id is not None
                else await device_repo.list_active_tokens_for_customer(customer_id)  # type: ignore[arg-type]
            )
            await uow.commit()
        return [row.fcm_token for row in rows]

    async def _record_success(self, job_id: UUID, *, worker_id: str) -> str:
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            updated = await repo.mark_sent(job_id, worker_id=worker_id)
            await uow.commit()
        return "SENT" if updated else "STALE_LOCK"

    async def _record_failure(
        self,
        job: OutboxJobModel,
        *,
        worker_id: str,
        error_message: str,
    ) -> str:
        now = self._now_fn()
        attempt_number = job.attempts + 1
        base_delay = 15.0 * (2 ** max(0, attempt_number - 1))
        jitter = self._jitter_fn(base_delay) if self._jitter_fn is not None else None
        delay = calculate_retry_delay_seconds(attempt_number, jitter_seconds=jitter)
        next_retry_at = now + delay
        async with self._uow_factory() as uow:
            repo = self._outbox_repo_factory(uow.session)
            outcome = await repo.mark_failed_attempt(
                job.id,
                worker_id=worker_id,
                now=now,
                next_retry_at=next_retry_at,
                error_message=error_message,
            )
            await uow.commit()
        if outcome == "DEAD_LETTER":
            logger.error(
                "outbox.job.dead_lettered",
                extra={"job_id": str(job.id), "job_type": job.job_type, "attempts": attempt_number},
            )
        return outcome


def _parse_uuid(raw: object) -> UUID | None:
    if isinstance(raw, UUID):
        return raw
    if isinstance(raw, str):
        try:
            return UUID(raw)
        except ValueError:
            return None
    return None
