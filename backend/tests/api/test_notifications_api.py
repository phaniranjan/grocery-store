from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.notifications.dependencies import get_device_notification_service
from app.modules.notifications.service import DeviceNotificationService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.api.test_checkout_api import _FakeAuthService
from tests.unit.test_outbox_worker_service import (
    _MemoryDeviceTokenRepo,
    _MemoryUoW,
    _NotificationsMemoryState,
)


def _build_notifications_app(
    state: _NotificationsMemoryState,
    users: dict[UUID, UserModel],
) -> tuple[FastAPI, Settings]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    svc = DeviceNotificationService(
        uow_factory=lambda: _MemoryUoW(state),
        device_repo_factory=lambda _s: _MemoryDeviceTokenRepo(state),
        now_fn=lambda: state.now,
    )
    app.dependency_overrides[get_device_notification_service] = lambda: svc
    app.dependency_overrides[get_auth_service] = lambda: _FakeAuthService(users)
    return app, settings


@pytest.mark.api
async def test_notifications_devices_auth_upsert_reassignment_and_idor_safe_delete() -> None:
    now = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)
    state = _NotificationsMemoryState(now)
    user_a = uuid4()
    user_b = uuid4()
    users = {
        user_a: UserModel(
            id=user_a,
            email="alice@example.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
        user_b: UserModel(
            id=user_b,
            email="bob@example.ie",
            password_hash="h",
            role=UserRole.CUSTOMER.value,
            is_active=True,
            created_at=now,
            updated_at=now,
        ),
    }

    app, settings = _build_notifications_app(state, users)
    token_a = create_access_token(subject=str(user_a), role=UserRole.CUSTOMER, settings=settings)
    token_b = create_access_token(subject=str(user_b), role=UserRole.CUSTOMER, settings=settings)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (
            await client.post(
                "/api/v1/notifications/devices",
                json={"platform": "IOS", "fcm_token": "device-token-123456"},
            )
        ).status_code == 401
        assert (
            await client.delete("/api/v1/notifications/devices/device-token-123456")
        ).status_code == 401

        bad = await client.post(
            "/api/v1/notifications/devices",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"platform": "WINDOWS", "fcm_token": "device-token-123456"},
        )
        assert bad.status_code == 422

        reg_a = await client.post(
            "/api/v1/notifications/devices",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"platform": "IOS", "fcm_token": "  device-token-123456  "},
        )
        assert reg_a.status_code == 200
        body_a = reg_a.json()
        assert body_a["platform"] == "IOS"
        assert body_a["is_active"] is True
        assert state.device_tokens["device-token-123456"].user_id == user_a

        # User B cannot deregister User A's token (IDOR-safe 204 no-op)
        idor_del = await client.delete(
            "/api/v1/notifications/devices/device-token-123456",
            headers={"Authorization": f"Bearer {token_b}"},
        )
        assert idor_del.status_code == 204
        assert state.device_tokens["device-token-123456"].is_active is True

        # User A deregisters own token -> inactive
        own_del = await client.delete(
            "/api/v1/notifications/devices/device-token-123456",
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert own_del.status_code == 204
        assert state.device_tokens["device-token-123456"].is_active is False

        # Re-registering same device under User B reactivates & reassigns ownership
        reg_b = await client.post(
            "/api/v1/notifications/devices",
            headers={"Authorization": f"Bearer {token_b}"},
            json={"platform": "ANDROID", "fcm_token": "device-token-123456"},
        )
        assert reg_b.status_code == 200
        assert reg_b.json()["platform"] == "ANDROID"
        assert reg_b.json()["is_active"] is True
        assert state.device_tokens["device-token-123456"].user_id == user_b
