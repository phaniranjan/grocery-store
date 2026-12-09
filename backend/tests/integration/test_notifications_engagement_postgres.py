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
from app.modules.notifications.schemas import MarketingConsentActionRequest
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
            ip_headers = {
                **cust_headers,
                "X-Forwarded-For": "198.51.100.42",
                "X-Request-Id": "req-c1",
            }
            assert (
                await client.post(
                    "/api/v1/notifications/consent",
                    json={"consent_granted": True, "source": "NOTIFICATIONS_PAGE"},
                    headers=ip_headers,
                )
            ).status_code == 200
            # Repeated opt-in & unrelated profile edit must NOT change granted timestamp or history
            granted_snapshot = (
                await client.get("/api/v1/notifications/preferences", headers=cust_headers)
            ).json()
            assert (
                await client.patch(
                    "/api/v1/customers/me",
                    json={"first_name": "AoifeUpdated", "marketing_opt_in": True},
                    headers=cust_headers,
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/notifications/consent",
                    json={"consent_granted": True, "source": "CHECKOUT"},
                    headers=cust_headers,
                )
            ).status_code == 200
            after_repeat = (
                await client.get("/api/v1/notifications/preferences", headers=cust_headers)
            ).json()
            assert (
                after_repeat["marketing_consent_granted_at"]
                == granted_snapshot["marketing_consent_granted_at"]
            )
            assert after_repeat["marketing_consent_source"] == "NOTIFICATIONS_PAGE"
            assert len(after_repeat["consent_history"]) == 1

            withdraw_resp = await client.patch(
                "/api/v1/notifications/preferences",
                json={"marketing_email_consent": False, "consent_source": "NOTIFICATIONS_PAGE"},
                headers={
                    **cust_headers,
                    "X-Forwarded-For": "198.51.100.43",
                    "X-Request-Id": "req-c2",
                },
            )
            assert withdraw_resp.status_code == 200
            hist_list = withdraw_resp.json()["consent_history"]
            assert len(hist_list) == 2
            assert hist_list[0]["consent_granted"] is False
            assert hist_list[1]["consent_granted"] is True
            assert withdraw_resp.json()["transactional_email_enabled"] is True

            # Verify DB trigger blocks UPDATE/DELETE on consent history prior to anonymization
            with pytest.raises(DBAPIError, match="append-only"):
                async with engine.begin() as conn:
                    await conn.execute(
                        text("DELETE FROM marketing_consent_history WHERE id = :id"),
                        {"id": UUID(hist_list[0]["id"])},
                    )
            with pytest.raises(DBAPIError, match="append-only"):
                async with engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE marketing_consent_history SET ip_address = NULL WHERE id = :id"
                        ),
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

            # Seed a password-reset outbox job containing email + token PII to verify full scrub
            async with SqlAlchemyUnitOfWork(session_factory) as reset_uow:
                await reset_uow.session.merge(
                    OutboxJobModel(
                        id=uuid4(),
                        job_type="EMAIL_PASSWORD_RESET",
                        dedupe_key=f"pw_reset:{uuid4()}",
                        payload={
                            "user_id": str(cust_user_id),
                            "email": "cust-orders@test.ie",
                            "encrypted_reset_token": "enc-secret-token",
                            "expires_at": (now + timedelta(minutes=30)).isoformat(),
                        },
                        status="SENT",
                        attempts=1,
                        max_attempts=5,
                        next_retry_at=now,
                        created_at=now,
                    )
                )
                await reset_uow.commit()

            # 5. GDPR account deletion scrubs notifications, attempts, consent IPs, and outbox
            del_resp = await client.delete("/api/v1/customers/me", headers=cust_headers)
            assert del_resp.status_code == 204
            async with engine.connect() as conn:
                notif_rows = (
                    (
                        await conn.execute(
                            text(
                                "SELECT user_id, recipient_domain, subject, summary, "
                                "last_error, status "
                                "FROM notifications WHERE customer_id = :cid"
                            ),
                            {"cid": cust_profile_id},
                        )
                    )
                    .mappings()
                    .all()
                )
                assert len(notif_rows) == 3
                assert all(r["user_id"] is None for r in notif_rows)
                assert all(r["recipient_domain"] is None for r in notif_rows)
                assert all(r["subject"] == "[REDACTED]" for r in notif_rows)
                assert all(r["summary"] == "[REDACTED]" for r in notif_rows)
                assert all(r["last_error"] is None for r in notif_rows)

                attempt_errors = (
                    await conn.scalars(
                        text(
                            "SELECT nda.error_message "
                            "FROM notification_delivery_attempts nda "
                            "JOIN notifications n ON n.id = nda.notification_id "
                            "WHERE n.customer_id = :cid"
                        ),
                        {"cid": cust_profile_id},
                    )
                ).all()
                assert len(attempt_errors) >= 3
                assert all(err is None for err in attempt_errors)

                consent_rows = (
                    (
                        await conn.execute(
                            text(
                                "SELECT id, consent_granted, source, ip_address, "
                                "actor_user_id, request_id "
                                "FROM marketing_consent_history WHERE customer_id = :cid"
                            ),
                            {"cid": cust_profile_id},
                        )
                    )
                    .mappings()
                    .all()
                )
                assert len(consent_rows) == 2
                assert all(r["ip_address"] is None for r in consent_rows)
                assert all(r["actor_user_id"] is None for r in consent_rows)
                assert all(r["request_id"] is None for r in consent_rows)

                outbox_payloads = (
                    await conn.scalars(
                        text(
                            "SELECT payload FROM outbox_jobs "
                            "WHERE payload->>'user_id' = :uid OR payload->>'customer_id' = :cid"
                        ),
                        {"uid": str(cust_user_id), "cid": str(cust_profile_id)},
                    )
                ).all()
                assert len(outbox_payloads) >= 3
                for p in outbox_payloads:
                    assert "email" not in p
                    assert "to_email" not in p
                    assert "encrypted_reset_token" not in p
                    assert "pickup_code" not in p

            # Trigger still rejects altering core consent evidence post-anonymization
            with pytest.raises(DBAPIError, match="append-only"):
                async with engine.begin() as conn:
                    await conn.execute(
                        text(
                            "UPDATE marketing_consent_history SET consent_granted = TRUE "
                            "WHERE id = :id"
                        ),
                        {"id": consent_rows[0]["id"]},
                    )
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_tx2_failure_recovery_and_consent_withdrawal_race(
    engagement_migrated_db: Settings,
) -> None:
    """Verify at-least-once recovery after Tx2 failure and lock-free SES dispatch cutoff race."""
    engine = create_db_engine(engagement_migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime.now(UTC)

    class _RaceProvider:
        provider_name = "pg_race_provider"

        def __init__(self) -> None:
            self.sent: list[tuple[str, str]] = []
            self.entered: asyncio.Event | None = None
            self.release: asyncio.Event | None = None

        async def send_email(
            self,
            *,
            to_email: str,
            subject: str,
            body_text: str,
            body_html: str | None = None,
        ) -> None:
            del body_text, body_html
            if self.entered is not None:
                self.entered.set()
            if self.release is not None:
                await self.release.wait()
            self.sent.append((to_email, subject))

    try:
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            ids = await _seed_postgres_world(uow.session, now)
            cust_user_id = ids["cust_user_id"]
            cust_profile_id = ids["profile_id"]
            await uow.commit()

        def _uow_factory() -> UnitOfWork:
            return SqlAlchemyUnitOfWork(session_factory)

        svc = CustomerNotificationService(uow_factory=_uow_factory)
        await svc.record_marketing_consent(
            cust_user_id,
            MarketingConsentActionRequest(consent_granted=True, source="NOTIFICATIONS_PAGE"),
        )

        # Part A: Tx2 outcome persistence fails after provider accepts email -> retry recovers SENT
        provider = _RaceProvider()
        fail_third_commit = [False]
        commit_counter = [0]

        class _Tx2FaultUoW(SqlAlchemyUnitOfWork):
            async def commit(self) -> None:
                if fail_third_commit[0]:
                    commit_counter[0] += 1
                    if commit_counter[0] == 3:
                        fail_third_commit[0] = False
                        raise RuntimeError("Transient DB failure after SES acceptance")
                await super().commit()

        faulty_processor = OutboxProcessorService(
            uow_factory=lambda: _Tx2FaultUoW(session_factory),
            email_dispatcher=provider,
            push_dispatcher=LoggingPushDispatcher(),
            outbox_encryption_key=engagement_migrated_db.outbox_encryption_key,
            jitter_fn=lambda _d: 0.0,
        )
        order_job_dk = f"order_confirmed:{uuid4()}"
        async with SqlAlchemyUnitOfWork(session_factory) as seed_uow:
            await seed_uow.session.merge(
                OutboxJobModel(
                    id=uuid4(),
                    job_type="SEND_EMAIL",
                    dedupe_key=order_job_dk,
                    payload={
                        "event": "ORDER_CONFIRMED",
                        "order_number": "GC-PG-TX2FAIL",
                        "customer_id": str(cust_profile_id),
                        "total_amount": "19.99",
                    },
                    status="PENDING",
                    attempts=0,
                    max_attempts=5,
                    next_retry_at=now,
                    created_at=now,
                )
            )
            await seed_uow.commit()

        fail_third_commit[0] = True
        first_tick = await faulty_processor.process_next_batch(worker_id="pg-tx2-w1")
        assert first_tick.retried == 1
        assert len(provider.sent) == 1

        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE outbox_jobs SET next_retry_at = :past WHERE dedupe_key = :dk"),
                {"past": now - timedelta(seconds=1), "dk": order_job_dk},
            )
        second_tick = await faulty_processor.process_next_batch(worker_id="pg-tx2-w1")
        assert second_tick.sent == 1
        assert len(provider.sent) == 2

        # Part B: Withdrawal while SES network I/O is in flight commits without holding DB locks,
        # lets already-authorized SES call finish, and blocks queued non-authorized campaign #2.
        clean_processor = OutboxProcessorService(
            uow_factory=_uow_factory,
            email_dispatcher=provider,
            push_dispatcher=LoggingPushDispatcher(),
            outbox_encryption_key=engagement_migrated_db.outbox_encryption_key,
            jitter_fn=lambda _d: 0.0,
        )
        assert (
            await svc.enqueue_marketing_notification(
                customer_id=cust_profile_id,
                event_type="PROMOTIONAL_OFFER",
                campaign_key="race-camp-1",
                subject="Inflight Promo",
                body="Inflight Promo Body",
            )
        ) is True
        assert (
            await svc.enqueue_marketing_notification(
                customer_id=cust_profile_id,
                event_type="PROMOTIONAL_OFFER",
                campaign_key="race-camp-2",
                subject="Queued Promo",
                body="Queued Promo Body",
            )
        ) is True

        provider.entered = asyncio.Event()
        provider.release = asyncio.Event()
        worker_task = asyncio.create_task(
            clean_processor.process_next_batch(worker_id="pg-race-w1", batch_size=1)
        )
        await provider.entered.wait()

        # Withdraw consent concurrently while camp-1 SES HTTP call is paused in flight
        withdrawn = await svc.record_marketing_consent(
            cust_user_id,
            MarketingConsentActionRequest(consent_granted=False, source="NOTIFICATIONS_PAGE"),
        )
        assert withdrawn.marketing_email_consent is False

        provider.release.set()
        race_tick_1 = await worker_task
        assert race_tick_1.sent == 1

        # Second queued campaign has not passed Tx1 cutoff yet -> must be SKIPPED cleanly
        race_tick_2 = await clean_processor.process_next_batch(worker_id="pg-race-w1", batch_size=5)
        assert race_tick_2.sent == 1
        inflight_subjects = [subj for _, subj in provider.sent]
        assert "Inflight Promo" in inflight_subjects
        assert "Queued Promo" not in inflight_subjects

        async with engine.connect() as conn:
            camp2_status = (
                (
                    await conn.execute(
                        text(
                            "SELECT status, skip_reason FROM notifications "
                            "WHERE subject = 'Queued Promo'"
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert camp2_status["status"] == "SKIPPED"
            assert camp2_status["skip_reason"] == "MARKETING_CONSENT_REQUIRED"
    finally:
        await engine.dispose()
