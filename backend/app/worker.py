import argparse
import asyncio
import contextlib
import logging
import os
import signal
import socket
import time
from collections.abc import Sequence

from app.config import Settings, get_settings
from app.core.database import create_db_engine, create_session_factory
from app.core.logging import configure_logging
from app.core.uow import SqlAlchemyUnitOfWork
from app.modules.checkout.dependencies import (
    build_payment_gateway,
    build_reconciliation_gateway,
)
from app.modules.notifications.dispatchers import (
    EmailDispatcher,
    FcmPushDispatcher,
    LoggingEmailDispatcher,
    LoggingPushDispatcher,
    PushDispatcher,
    SesEmailDispatcher,
)
from app.modules.notifications.service import OutboxProcessorService
from app.modules.payments.reconciliation_service import StripeReconciliationService
from app.modules.payments.service import PaymentLifecycleService

logger = logging.getLogger(__name__)


def build_worker_id() -> str:
    """Build a unique worker identifier combining hostname, PID, and task slot."""
    return f"{socket.gethostname()}:{os.getpid()}"[:100]


def build_email_dispatcher(settings: Settings) -> EmailDispatcher:
    """Build AWS SES v2 dispatcher when enabled, or structured logging fallback."""
    if settings.ses_enabled:
        if (
            not settings.ses_from_email
            or not settings.ses_access_key_id
            or not settings.ses_secret_access_key
        ):
            raise ValueError(
                "SES_ENABLED=true requires SES_FROM_EMAIL, SES_ACCESS_KEY_ID, "
                "and SES_SECRET_ACCESS_KEY."
            )
        return SesEmailDispatcher(
            region=settings.ses_region,
            from_email=settings.ses_from_email,
            access_key_id=settings.ses_access_key_id,
            secret_access_key=settings.ses_secret_access_key,
            endpoint_url=settings.ses_endpoint_url,
        )
    return LoggingEmailDispatcher()


def build_push_dispatcher(settings: Settings) -> PushDispatcher:
    """Build FCM HTTP v1 dispatcher when enabled, or structured logging fallback."""
    if settings.fcm_enabled:
        if not settings.fcm_project_id or not settings.fcm_access_token:
            raise ValueError("FCM_ENABLED=true requires FCM_PROJECT_ID and FCM_ACCESS_TOKEN.")
        token = settings.fcm_access_token
        return FcmPushDispatcher(
            project_id=settings.fcm_project_id,
            access_token_provider=lambda: token,
        )
    return LoggingPushDispatcher()


class OutboxWorker:
    """Async worker loop executing outbox polling, 60s lease reaping, and stale sweep."""

    def __init__(
        self,
        *,
        processor: OutboxProcessorService,
        settings: Settings,
        worker_id: str | None = None,
    ) -> None:
        self._processor = processor
        self._settings = settings
        self.worker_id = worker_id or build_worker_id()
        self._stop_event = asyncio.Event()

    def request_stop(self) -> None:
        """Signal the worker loop to exit cleanly after the current tick."""
        self._stop_event.set()

    async def run_once(self, *, run_maintenance: bool = True) -> None:
        """Execute one reap/schedule pass (optional) and one outbox batch tick."""
        if run_maintenance:
            await self._processor.reap_stuck_leases()
            await self._processor.schedule_periodic_stale_payment_recovery(
                interval_seconds=self._settings.outbox_stale_recovery_interval_seconds,
            )
            await self._processor.schedule_daily_stripe_reconciliation()
        await self._processor.process_next_batch(
            worker_id=self.worker_id,
            batch_size=self._settings.outbox_batch_size,
            lease_ttl_seconds=self._settings.outbox_lease_ttl_seconds,
            execution_timeout_seconds=self._settings.outbox_execution_timeout_seconds,
        )
        if run_maintenance:
            await self._processor.get_health_metrics()

    async def run_forever(self) -> None:
        """Run polling, lease reaping, and periodic recovery loops until stopped."""
        logger.info("outbox.worker.started", extra={"worker_id": self.worker_id})
        last_reap = 0.0
        last_schedule = 0.0
        while not self._stop_event.is_set():
            now_mono = time.monotonic()
            if now_mono - last_reap >= self._settings.outbox_reap_interval_seconds:
                await self._processor.reap_stuck_leases()
                await self._processor.get_health_metrics()
                last_reap = now_mono
            if now_mono - last_schedule >= self._settings.outbox_stale_recovery_interval_seconds:
                await self._processor.schedule_periodic_stale_payment_recovery(
                    interval_seconds=self._settings.outbox_stale_recovery_interval_seconds,
                )
                await self._processor.schedule_daily_stripe_reconciliation()
                last_schedule = now_mono

            result = await self._processor.process_next_batch(
                worker_id=self.worker_id,
                batch_size=self._settings.outbox_batch_size,
                lease_ttl_seconds=self._settings.outbox_lease_ttl_seconds,
                execution_timeout_seconds=self._settings.outbox_execution_timeout_seconds,
            )
            if result.claimed >= self._settings.outbox_batch_size:
                continue

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.outbox_poll_interval_seconds,
                )
        logger.info("outbox.worker.stopped", extra={"worker_id": self.worker_id})


async def run_worker_main(*, once: bool = False, settings: Settings | None = None) -> None:
    """Bootstrap database engine, processor, and run worker loop."""
    resolved = settings or get_settings()
    configure_logging(resolved.log_level)
    engine = create_db_engine(resolved)
    session_factory = create_session_factory(engine)
    uow_factory = lambda: SqlAlchemyUnitOfWork(session_factory)  # noqa: E731
    payment_lifecycle = PaymentLifecycleService(
        uow_factory=uow_factory,
        gateway=build_payment_gateway(resolved, uow_factory=uow_factory),
        webhook_secret=resolved.stripe_webhook_secret,
        webhook_tolerance_seconds=resolved.stripe_webhook_tolerance_seconds,
    )
    reconciliation_service = StripeReconciliationService(
        uow_factory=uow_factory,
        gateway=build_reconciliation_gateway(resolved),
        alert_email=resolved.reconciliation_alert_email,
    )
    processor = OutboxProcessorService(
        uow_factory=uow_factory,
        email_dispatcher=build_email_dispatcher(resolved),
        push_dispatcher=build_push_dispatcher(resolved),
        outbox_encryption_key=resolved.outbox_encryption_key,
        stale_payment_recovery_fn=payment_lifecycle.recover_stale_payments,
        stripe_reconciliation_fn=reconciliation_service.reconcile_from_outbox_payload,
    )
    worker = OutboxWorker(processor=processor, settings=resolved)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, worker.request_stop)

    try:
        if once:
            await worker.run_once(run_maintenance=True)
        else:
            await worker.run_forever()
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint (`python -m app.worker`)."""
    parser = argparse.ArgumentParser(description="Grocery Commerce Outbox & Recovery Worker")
    parser.add_argument("--once", action="store_true", help="Run a single poll+reap pass and exit")
    args = parser.parse_args(argv)
    asyncio.run(run_worker_main(once=args.once))


if __name__ == "__main__":
    main()
