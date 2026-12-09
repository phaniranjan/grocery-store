from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.notifications.dependencies import get_customer_notification_service
from app.modules.notifications.models import (
    DeliveryAttemptStatus,
    NotificationCategory,
    NotificationChannel,
    NotificationDeliveryAttemptModel,
    NotificationModel,
    NotificationStatus,
    OutboxJobModel,
)
from app.modules.notifications.service import CustomerNotificationService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService
from tests.unit.test_customer_engagement_notifications import (
    _EngagementMemoryState,
    _MemoryCustomerNotificationRepo,
)
from tests.unit.test_outbox_worker_service import _MemoryUoW


def _build_app(
    state: _EngagementMemoryState, users: dict[UUID, UserModel]
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    svc = CustomerNotificationService(
        uow_factory=lambda: _MemoryUoW(state),
        repo_factory=lambda _s: _MemoryCustomerNotificationRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_customer_notification_service] = lambda: svc
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings


@pytest.mark.api
async def test_customer_and_admin_engagement_notifications_rbac_ownership_and_sanitization() -> (
    None
):
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    state = _EngagementMemoryState(now)

    cust_a_user = uuid4()
    cust_a_profile = uuid4()
    cust_b_user = uuid4()
    cust_b_profile = uuid4()
    picker_user = uuid4()
    manager_user = uuid4()

    users = {
        cust_a_user: UserModel(
            id=cust_a_user,
            email="alice@grocerystore.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        cust_b_user: UserModel(
            id=cust_b_user,
            email="bob@grocerystore.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        picker_user: UserModel(
            id=picker_user,
            email="picker@grocerystore.ie",
            password_hash="h",
            role=UserRole.PICKER_STAFF.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        manager_user: UserModel(
            id=manager_user,
            email="manager@grocerystore.ie",
            password_hash="h",
            role=UserRole.STORE_MANAGER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    }
    state.users_by_id.update(users)
    for uid, pid, name in (
        (cust_a_user, cust_a_profile, "Alice"),
        (cust_b_user, cust_b_profile, "Bob"),
    ):
        prof = CustomerProfileModel(
            id=pid,
            user_id=uid,
            first_name=name,
            last_name="Shopper",
            phone="+353871112233",
            default_substitution_pref="ALLOW_SIMILAR",
            marketing_opt_in=False,
            created_at=now,
            updated_at=now,
        )
        state.profiles_by_id[pid] = prof
        state.profiles_by_user[uid] = prof

    # Seed Customer A failed notification with internal error and Customer B notification
    failed_job_id = uuid4()
    state.jobs[failed_job_id] = OutboxJobModel(
        id=failed_job_id,
        job_type="SEND_EMAIL",
        dedupe_key="order_confirmed:failed-1",
        payload={"event": "ORDER_CONFIRMED", "order_number": "GC-2026-FAIL"},
        status="DEAD_LETTER",
        attempts=5,
        max_attempts=5,
        next_retry_at=now,
        last_error="SES 500 secret-internal-host",
        created_at=now,
    )
    notif_a_id = uuid4()
    state.notifications[notif_a_id] = NotificationModel(
        id=notif_a_id,
        customer_id=cust_a_profile,
        user_id=cust_a_user,
        outbox_job_id=failed_job_id,
        category=NotificationCategory.TRANSACTIONAL.value,
        channel=NotificationChannel.EMAIL.value,
        event_type="ORDER_CONFIRMED",
        idempotency_key="order_confirmed:failed-1:EMAIL",
        order_number="GC-2026-FAIL",
        recipient_domain="grocerystore.ie",
        subject="Payment received & order GC-2026-FAIL confirmed",
        summary="Order GC-2026-FAIL is confirmed.",
        status=NotificationStatus.DEAD_LETTER.value,
        attempts=5,
        last_error="SES 500 secret-internal-host",
        failed_at=now,
        created_at=now,
        updated_at=now,
    )
    state.attempts.append(
        NotificationDeliveryAttemptModel(
            id=uuid4(),
            notification_id=notif_a_id,
            outbox_job_id=failed_job_id,
            attempt_number=1,
            provider_name="ses",
            status=DeliveryAttemptStatus.FAILED.value,
            error_message="SES 500 secret-internal-host",
            attempted_at=now,
        )
    )
    notif_b_id = uuid4()
    state.notifications[notif_b_id] = NotificationModel(
        id=notif_b_id,
        customer_id=cust_b_profile,
        user_id=cust_b_user,
        category=NotificationCategory.TRANSACTIONAL.value,
        channel=NotificationChannel.EMAIL.value,
        event_type="ORDER_DELIVERED",
        idempotency_key="order_delivered:b:EMAIL",
        order_number="GC-2026-BOB",
        recipient_domain="grocerystore.ie",
        subject="Order GC-2026-BOB delivered",
        summary="Delivered",
        status=NotificationStatus.SENT.value,
        attempts=1,
        sent_at=now,
        created_at=now,
        updated_at=now,
    )

    app, settings = _build_app(state, users)
    tok_a = create_access_token(subject=str(cust_a_user), role=UserRole.CUSTOMER, settings=settings)
    tok_picker = create_access_token(
        subject=str(picker_user), role=UserRole.PICKER_STAFF, settings=settings
    )
    tok_mgr = create_access_token(
        subject=str(manager_user), role=UserRole.STORE_MANAGER, settings=settings
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/api/v1/notifications/preferences")).status_code == 401
        assert (await client.get("/api/v1/admin/notifications")).status_code == 401

        # Customer A cannot see Bob's notification and never sees internal last_error
        hist_a = await client.get(
            "/api/v1/notifications/history",
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert hist_a.status_code == 200
        hist_body = hist_a.json()
        assert hist_body["total"] == 1
        assert hist_body["items"][0]["order_number"] == "GC-2026-FAIL"
        assert "last_error" not in hist_body["items"][0]
        assert "secret-internal-host" not in hist_a.text

        # Preferences + explicit consent & withdrawal
        grant_resp = await client.post(
            "/api/v1/notifications/consent",
            json={"consent_granted": True, "source": "NOTIFICATIONS_PAGE"},
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert grant_resp.status_code == 200
        assert grant_resp.json()["marketing_email_consent"] is True

        withdraw_resp = await client.patch(
            "/api/v1/notifications/preferences",
            json={"marketing_email_consent": False, "consent_source": "ACCOUNT_SETTINGS"},
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert withdraw_resp.status_code == 200
        assert withdraw_resp.json()["marketing_email_consent"] is False
        assert withdraw_resp.json()["transactional_email_enabled"] is True
        assert len(withdraw_resp.json()["consent_history"]) == 2

        # RBAC: CUSTOMER and PICKER_STAFF are blocked from admin notifications
        for forbidden_tok in (tok_a, tok_picker):
            assert (
                await client.get(
                    "/api/v1/admin/notifications",
                    headers={"Authorization": f"Bearer {forbidden_tok}"},
                )
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/admin/notifications/{notif_a_id}/retry",
                    headers={"Authorization": f"Bearer {forbidden_tok}"},
                )
            ).status_code == 403

        # STORE_MANAGER can inspect failed attempts & safely retry DEAD_LETTER notification
        mgr_list = await client.get(
            "/api/v1/admin/notifications?status=DEAD_LETTER",
            headers={"Authorization": f"Bearer {tok_mgr}"},
        )
        assert mgr_list.status_code == 200
        assert mgr_list.json()["dead_letter_count"] == 1
        assert mgr_list.json()["items"][0]["can_retry"] is True

        mgr_detail = await client.get(
            f"/api/v1/admin/notifications/{notif_a_id}",
            headers={"Authorization": f"Bearer {tok_mgr}"},
        )
        assert mgr_detail.status_code == 200
        assert len(mgr_detail.json()["delivery_attempts"]) == 1
        assert mgr_detail.json()["outbox_status"] == "DEAD_LETTER"

        retry_resp = await client.post(
            f"/api/v1/admin/notifications/{notif_a_id}/retry",
            headers={"Authorization": f"Bearer {tok_mgr}"},
        )
        assert retry_resp.status_code == 200
        assert retry_resp.json()["requeued"] is True
        assert retry_resp.json()["notification"]["status"] == "PENDING"
        assert retry_resp.json()["notification"]["outbox_status"] == "PENDING"

        # SENT notifications cannot be retried
        assert (
            await client.post(
                f"/api/v1/admin/notifications/{notif_b_id}/retry",
                headers={"Authorization": f"Bearer {tok_mgr}"},
            )
        ).status_code == 409
