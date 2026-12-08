import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.database import create_db_engine, create_session_factory
from app.core.uow import SqlAlchemyUnitOfWork, UnitOfWork
from app.main import create_app
from app.modules.notifications.dispatchers import LoggingPushDispatcher, OutboxDispatchError
from app.modules.notifications.models import OutboxJobModel
from app.modules.notifications.service import (
    CustomerNotificationService,
    OutboxProcessorService,
)
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_orders_postgres import _seed_postgres_world
from tests.integration.test_payments_postgres import _run_alembic


class _PgControllableEmailProvider:
    provider_name = "pg_test_email"

    def __init__(self) -> None:
        self.fail_events: set[str] = set()
        self.sent: list[tuple[str, str]] = []
        self._lock = asyncio.Lock()

    async def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        body_text: str,
        body_html: str | None = None,
    ) -> None:
        del body_text
        assert body_html is not None
        assert "Grocery Store" in body_html
        await asyncio.sleep(0.01)
        for marker in self.fail_events:
            if marker in subject:
                raise OutboxDispatchError(f"Transient provider failure for {marker}")
        async with self._lock:
            self.sent.append((to_email, subject))


@pytest.fixture
async def engagement_migrated_db() -> AsyncIterator[Settings]:
    """Upgrade PostgreSQL 16 schema cleanly for customer engagement tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings(
            app_env="local",
            enable_local_payment_simulation=True,
            stripe_secret_key="",
        )
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_postgres_engagement_outbox_consent_concurrency_retry_and_gdpr(
    engagement_migrated_db: Settings,
) -> None:
    app = create_app(engagement_migrated_db)
    engine = create_db_engine(engagement_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)
    provider = _PgControllableEmailProvider()

    try:
        async with (
            app.router.lifespan_context(app),
            SqlAlchemyUnitOfWork(session_factory) as uow,
        ):
            ids = await _seed_postgres_world(uow.session, now)
            cust_user_id = ids["cust_user_id"]
            cust_profile_id = ids["profile_id"]
            mgr_user_id = uuid4()
            await uow.session.execute(
                text(
                    """
                    INSERT INTO users (
                        id, email, password_hash, role, is_active, created_at, updated_at
                    )
                    VALUES (
                        :id, 'mgr-engage@grocerystore.ie', 'hash', 'STORE_MANAGER',
                        TRUE, :now, :now
                    )
                    """
                ),
                {"id": mgr_user_id, "now": now},
            )
            await uow.commit()

        from app.core.security import UserRole, create_access_token

        cust_token = create_access_token(
            subject=str(cust_user_id),
            role=UserRole.CUSTOMER,
            settings=engagement_migrated_db,
        )
        mgr_token = create_access_token(
            subject=str(mgr_user_id),
            role=UserRole.STORE_MANAGER,
            settings=engagement_migrated_db,
        )
        cust_headers = {"Authorization": f"Bearer {cust_token}"}
        mgr_headers = {"Authorization": f"Bearer {mgr_token}"}

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Default preferences: transactional=True, marketing=False (no auto-grant)
            pref_resp = await client.get("/api/v1/notifications/preferences", headers=cust_headers)
            assert pref_resp.status_code == 200
            assert pref_resp.json()["transactional_email_enabled"] is True
            assert pref_resp.json()["marketing_email_consent"] is False

            # Grant & withdraw marketing consent -> immutable history trigger enforced
            assert (
                await client.post(
                    "/api/v1/notifications/consent",
                    json={"consent_granted": True, "source": "NOTIFICATIONS_PAGE"},
                    headers=cust_headers,
                )
            ).status_code == 200
            withdraw_resp = await client.patch(
                "/api/v1/notifications/preferences",
                json={"marketing_email_consent": False, "consent_source": "NOTIFICATIONS_PAGE"},
                headers=cust_headers,
            )
            assert withdraw_resp.status_code == 200
            hist_list = withdraw_resp.json()["consent_history"]
            assert len(hist_list) == 2
            assert hist_list[0]["consent_granted"] is False
            assert hist_list[1]["consent_granted"] is True
            assert withdraw_resp.json()["transactional_email_enabled"] is True

            # Verify DB trigger blocks UPDATE/DELETE on marketing_consent_history
            with pytest.raises(DBAPIError, match="append-only"):
                async with engine.begin() as conn:
                    await conn.execute(
                        text("DELETE FROM marketing_consent_history WHERE id = :id"),
                        {"id": UUID(hist_list[0]["id"])},
                    )

            # 2. Enqueue transactional + marketing outbox jobs & run concurrent workers
            def _uow_factory() -> UnitOfWork:
                return SqlAlchemyUnitOfWork(session_factory)

            uow_factory = _uow_factory
            engagement_svc = CustomerNotificationService(uow_factory=uow_factory)

            # Direct marketing job enqueued before withdrawal check -> worker must SKIP it
            order_id = uuid4()
            dedupe_tx = f"order_confirmed:{order_id}"
            dedupe_mkt = f"marketing:winter-offer:{cust_profile_id}"
            async with SqlAlchemyUnitOfWork(session_factory) as seed_uow:
                await seed_uow.session.merge(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=dedupe_tx,
                        payload={
                            "event": "ORDER_CONFIRMED",
                            "order_id": str(order_id),
                            "order_number": "GC-PG-1001",
                            "customer_id": str(cust_profile_id),
                            "total_amount": "55.00",
                        },
                        status="PENDING",
                        attempts=0,
                        max_attempts=2,
                        next_retry_at=now,
                        created_at=now,
                    )
                )
                await seed_uow.session.merge(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="SEND_EMAIL",
                        dedupe_key=dedupe_mkt,
                        payload={
                            "category": "MARKETING",
                            "event": "PROMOTIONAL_OFFER",
                            "customer_id": str(cust_profile_id),
                            "subject": "Winter Promo Offer",
                            "body": "15% off",
                        },
                        status="PENDING",
                        attempts=0,
                        max_attempts=5,
                        next_retry_at=now,
                        created_at=now,
                    )
                )
                await seed_uow.commit()

            # Simulate transient failure first so ORDER_CONFIRMED exhausts to DEAD_LETTER
            provider.fail_events.add("GC-PG-1001")
            processor_w1 = OutboxProcessorService(
                uow_factory=uow_factory,
                email_dispatcher=provider,
                push_dispatcher=LoggingPushDispatcher(),
                outbox_encryption_key=engagement_migrated_db.outbox_encryption_key,
                jitter_fn=lambda _d: 0.0,
            )
            processor_w2 = OutboxProcessorService(
                uow_factory=uow_factory,
                email_dispatcher=provider,
                push_dispatcher=LoggingPushDispatcher(),
                outbox_encryption_key=engagement_migrated_db.outbox_encryption_key,
                jitter_fn=lambda _d: 0.0,
            )

            # Two concurrent workers race on initial batch -> marketing SKIPPED, tx RETRIED once
            r1, r2 = await asyncio.gather(
                processor_w1.process_next_batch(worker_id="pg-w1", batch_size=10),
                processor_w2.process_next_batch(worker_id="pg-w2", batch_size=10),
            )
            assert r1.claimed + r2.claimed == 2
            assert len(provider.sent) == 0

            # Force next_retry_at due now -> second attempt exhausts max_attempts=2 -> DEAD_LETTER
            async with engine.begin() as conn:
                await conn.execute(
                    text("UPDATE outbox_jobs SET next_retry_at = :past WHERE dedupe_key = :dk"),
                    {"past": now - timedelta(seconds=1), "dk": dedupe_tx},
                )
            tick2 = await processor_w1.process_next_batch(worker_id="pg-w1", batch_size=10)
            assert tick2.dead_lettered == 1

            # Manager retries DEAD_LETTER notification and provider recovers
            provider.fail_events.clear()
            admin_list = (
                await client.get(
                    "/api/v1/admin/notifications?status=DEAD_LETTER", headers=mgr_headers
                )
            ).json()
            assert admin_list["dead_letter_count"] == 1
            dead_notif_id = admin_list["items"][0]["id"]

            assert (
                await client.post(
                    f"/api/v1/admin/notifications/{dead_notif_id}/retry",
                    headers=mgr_headers,
                )
            ).status_code == 200

            tick3 = await processor_w1.process_next_batch(worker_id="pg-w1", batch_size=10)
            assert tick3.sent == 1
            assert len(provider.sent) == 1
            assert "GC-PG-1001" in provider.sent[0][1]

            # 3. Stuck PROCESSING lease recovery without duplicate delivery
            lease_job_id = uuid4()
            async with SqlAlchemyUnitOfWork(session_factory) as lease_uow:
                await lease_uow.session.merge(
                    OutboxJobModel(
                        id=lease_job_id,
                        job_type="SEND_EMAIL",
                        dedupe_key=f"order_delivered:{uuid4()}",
                        payload={
                            "event": "ORDER_DELIVERED",
                            "order_number": "GC-PG-REAP",
                            "customer_id": str(cust_profile_id),
                        },
                        status="PROCESSING",
                        attempts=0,
                        max_attempts=5,
                        next_retry_at=now,
                        locked_by="crashed-worker",
                        locked_at=now - timedelta(minutes=10),
                        lease_expires_at=now - timedelta(minutes=5),
                        created_at=now,
                    )
                )
                await lease_uow.commit()

            reap = await processor_w1.reap_stuck_leases()
            assert reap.reclaimed_to_pending == 1
            tick_reaped = await processor_w1.process_next_batch(worker_id="pg-w1", batch_size=10)
            assert tick_reaped.sent == 1
            assert any("GC-PG-REAP" in subj for _, subj in provider.sent)

            # 4. Duplicate marketing check remains blocked after consent withdrawal
            assert (
                await engagement_svc.enqueue_marketing_notification(
                    customer_id=cust_profile_id,
                    event_type="PROMOTIONAL_OFFER",
                    campaign_key="blocked-after-withdraw",
                    subject="Blocked",
                    body="Blocked",
                )
            ) is False

            # Customer history omits internal errors and shows both SENT + SKIPPED entries safely
            hist = (await client.get("/api/v1/notifications/history", headers=cust_headers)).json()
            assert hist["total"] == 3
            assert all("last_error" not in item for item in hist["items"])

            # 5. GDPR account deletion scrubs notification domain & logs withdrawal
            del_resp = await client.delete("/api/v1/customers/me", headers=cust_headers)
            assert del_resp.status_code == 204
            async with engine.connect() as conn:
                domains = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT DISTINCT recipient_domain FROM notifications "
                                "WHERE customer_id = :cid"
                            ),
                            {"cid": cust_profile_id},
                        )
                    ).all()
                )
                assert domains == {"anonymized.local"}
    finally:
        await engine.dispose()
