import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.database import create_db_engine, create_session_factory
from app.core.exceptions import AuthenticationError, RateLimitExceededError
from app.core.security import (
    PasswordHasher,
    UserRole,
    create_access_token,
    decrypt_outbox_secret,
    hash_token_sha256,
)
from app.core.uow import SqlAlchemyUnitOfWork
from app.main import create_app
from app.modules.auth.dependencies import (
    require_admin,
    require_picker_staff,
    require_store_manager,
)
from app.modules.auth.maintenance import purge_stale_rate_limit_events
from app.modules.auth.models import PasswordResetTokenModel
from app.modules.auth.rate_limiter import PostgresSlidingWindowRateLimiter
from app.modules.auth.repository import SqlAlchemyAuthRepository
from app.modules.auth.schemas import (
    AuthenticatedUserResponse,
    PasswordResetConfirmRequest,
    PasswordResetResponse,
)
from app.modules.auth.service import AuthService
from fastapi import APIRouter, Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _run_alembic(*args: str) -> None:
    alembic_exe = Path(sys.executable).with_name("alembic")
    cmd = (
        [str(alembic_exe), *args]
        if alembic_exe.exists()
        else [sys.executable, "-m", "alembic", *args]
    )
    subprocess.run(cmd, cwd=BACKEND_ROOT, check=True, capture_output=True, text=True)


@pytest.fixture
async def migrated_db() -> AsyncIterator[Settings]:
    """Upgrade schema cleanly before running PostgreSQL 16 security tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


def _mount_rbac_probe_routes(app: object) -> None:
    """Attach isolated probe routes to verify FastAPI + RBAC enforcement across all 4 roles."""
    probe_router = APIRouter(prefix="/api/v1/_rbac_probe", tags=["rbac-test"])

    @probe_router.get("/picker-orders")
    async def picker_orders(
        user: Annotated[AuthenticatedUserResponse, Depends(require_picker_staff)],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    @probe_router.get("/manager-vat-summary")
    async def manager_vat_summary(
        user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    @probe_router.post("/manager-refunds")
    async def manager_refunds(
        user: Annotated[AuthenticatedUserResponse, Depends(require_store_manager)],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    @probe_router.get("/admin-audit-logs")
    async def admin_audit_logs(
        user: Annotated[AuthenticatedUserResponse, Depends(require_admin)],
    ) -> dict[str, str]:
        return {"role": user.role.value}

    app.include_router(probe_router)  # type: ignore[attr-defined]


@pytest.mark.integration
async def test_rbac_matrix_restricts_picker_staff_and_customer_in_postgres(
    migrated_db: Settings,
) -> None:
    app = create_app(migrated_db)
    _mount_rbac_probe_routes(app)

    hasher = PasswordHasher()
    pw_hash = hasher.hash_password("StaffPassword123!")
    tokens_by_role: dict[UserRole, str] = {}

    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        engine = app.state.db_engine
        async with engine.begin() as conn:
            for role in UserRole:
                uid = uuid4()
                await conn.execute(
                    text(
                        "INSERT INTO users (id, email, password_hash, role, is_active) "
                        "VALUES (:id, :email, :pw_hash, :role, TRUE)"
                    ),
                    {
                        "id": uid,
                        "email": f"rbac-{role.value.lower()}@example.ie",
                        "pw_hash": pw_hash,
                        "role": role.value,
                    },
                )
                tokens_by_role[role] = create_access_token(
                    subject=str(uid),
                    role=role,
                    settings=migrated_db,
                )

        assert (await client.get("/api/v1/_rbac_probe/picker-orders")).status_code == 401
        assert (await client.get("/api/v1/auth/me")).status_code == 401

        me_picker = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {tokens_by_role[UserRole.PICKER_STAFF]}"},
        )
        assert me_picker.status_code == 200
        assert me_picker.json()["role"] == UserRole.PICKER_STAFF.value

        cust_headers = {"Authorization": f"Bearer {tokens_by_role[UserRole.CUSTOMER]}"}
        assert (
            await client.get("/api/v1/_rbac_probe/picker-orders", headers=cust_headers)
        ).status_code == 403
        assert (
            await client.get("/api/v1/_rbac_probe/manager-vat-summary", headers=cust_headers)
        ).status_code == 403
        assert (
            await client.post("/api/v1/_rbac_probe/manager-refunds", headers=cust_headers)
        ).status_code == 403
        assert (
            await client.get("/api/v1/_rbac_probe/admin-audit-logs", headers=cust_headers)
        ).status_code == 403

        picker_headers = {"Authorization": f"Bearer {tokens_by_role[UserRole.PICKER_STAFF]}"}
        assert (
            await client.get("/api/v1/_rbac_probe/picker-orders", headers=picker_headers)
        ).status_code == 200
        for method, path in (
            ("GET", "/api/v1/_rbac_probe/manager-vat-summary"),
            ("POST", "/api/v1/_rbac_probe/manager-refunds"),
            ("GET", "/api/v1/_rbac_probe/admin-audit-logs"),
        ):
            resp = await client.request(method, path, headers=picker_headers)
            assert resp.status_code == 403
            assert resp.json()["error"]["code"] == "INSUFFICIENT_PERMISSIONS"

        mgr_headers = {"Authorization": f"Bearer {tokens_by_role[UserRole.STORE_MANAGER]}"}
        assert (
            await client.get("/api/v1/_rbac_probe/picker-orders", headers=mgr_headers)
        ).status_code == 200
        assert (
            await client.get("/api/v1/_rbac_probe/manager-vat-summary", headers=mgr_headers)
        ).status_code == 200
        assert (
            await client.post("/api/v1/_rbac_probe/manager-refunds", headers=mgr_headers)
        ).status_code == 200
        assert (
            await client.get("/api/v1/_rbac_probe/admin-audit-logs", headers=mgr_headers)
        ).status_code == 403

        admin_headers = {"Authorization": f"Bearer {tokens_by_role[UserRole.ADMIN]}"}
        assert (
            await client.get("/api/v1/_rbac_probe/picker-orders", headers=admin_headers)
        ).status_code == 200
        assert (
            await client.get("/api/v1/_rbac_probe/manager-vat-summary", headers=admin_headers)
        ).status_code == 200
        assert (
            await client.post("/api/v1/_rbac_probe/manager-refunds", headers=admin_headers)
        ).status_code == 200
        assert (
            await client.get("/api/v1/_rbac_probe/admin-audit-logs", headers=admin_headers)
        ).status_code == 200


@pytest.mark.integration
async def test_password_reset_flow_ttl_single_use_and_session_revocation_in_postgres(
    migrated_db: Settings,
) -> None:
    app = create_app(migrated_db)

    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://testserver",
        ) as client,
    ):
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "pg-reset@example.ie",
                "password": "InitialPassword123!",
                "first_name": "Paddy",
                "last_name": "Kavanagh",
                "phone": "+353871234571",
            },
        )
        assert reg_resp.status_code == 201
        user_id = UUID(reg_resp.json()["user"]["id"])
        t1 = reg_resp.json()["refresh_token"]

        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": "pg-reset@example.ie", "password": "InitialPassword123!"},
        )
        assert login_resp.status_code == 200
        t2 = login_resp.json()["refresh_token"]

        unknown_req = await client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "nonexistent@example.ie"},
        )
        known_req = await client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "pg-reset@example.ie"},
        )
        assert unknown_req.status_code == 202
        assert known_req.status_code == 202
        assert unknown_req.json() == known_req.json()

        engine = app.state.db_engine
        async with engine.connect() as conn:
            reset_row = (
                await conn.execute(
                    text(
                        "SELECT token_hash, used_at, "
                        "EXTRACT(EPOCH FROM (expires_at - created_at)) AS ttl_seconds "
                        "FROM password_reset_tokens WHERE user_id = :uid"
                    ),
                    {"uid": user_id},
                )
            ).one()
            assert reset_row.used_at is None
            assert reset_row.ttl_seconds == pytest.approx(1800.0, abs=2.0)

            outbox_row = (
                await conn.execute(
                    text(
                        "SELECT job_type, payload FROM outbox_jobs "
                        "WHERE job_type = 'EMAIL_PASSWORD_RESET'"
                    )
                )
            ).one()
            assert "reset_token" not in outbox_row.payload
            encrypted_token = str(outbox_row.payload["encrypted_reset_token"])
            raw_token = decrypt_outbox_secret(
                encrypted_token,
                key=migrated_db.outbox_encryption_key,
                associated_data=f"password_reset:{user_id}",
            )
            assert encrypted_token != raw_token
            assert reset_row.token_hash == hash_token_sha256(raw_token)
            assert reset_row.token_hash != raw_token

        # Confirm reset concurrently twice: FOR UPDATE ensures exactly one succeeds.
        session_factory = create_session_factory(engine)
        pre_lock_barrier = asyncio.Barrier(2)

        class _ContendedResetRepo(SqlAlchemyAuthRepository):
            async def get_password_reset_token_by_hash(
                self,
                token_hash: str,
                *,
                for_update: bool = False,
            ) -> PasswordResetTokenModel | None:
                await asyncio.wait_for(pre_lock_barrier.wait(), timeout=10.0)
                return await super().get_password_reset_token_by_hash(
                    token_hash, for_update=for_update
                )

        contended_service = AuthService(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            settings=migrated_db,
            password_hasher=PasswordHasher(),
            auth_repo_factory=_ContendedResetRepo,
        )
        confirm_payload = PasswordResetConfirmRequest(
            token=raw_token,
            new_password="ResetNewPassword999!",
        )
        results = await asyncio.gather(
            contended_service.confirm_password_reset(confirm_payload),
            contended_service.confirm_password_reset(confirm_payload),
            return_exceptions=True,
        )
        successes = [r for r in results if isinstance(r, PasswordResetResponse)]
        failures = [r for r in results if isinstance(r, AuthenticationError)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert failures[0].code == "INVALID_RESET_TOKEN"

        async with engine.connect() as conn:
            used_at = await conn.scalar(
                text("SELECT used_at FROM password_reset_tokens WHERE user_id = :uid"),
                {"uid": user_id},
            )
            active_refresh = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM refresh_tokens "
                    "WHERE user_id = :uid AND revoked_at IS NULL"
                ),
                {"uid": user_id},
            )
            assert used_at is not None
            assert active_refresh == 0

        # Both prior refresh tokens rejected after password reset
        for old_rt in (t1, t2):
            resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_rt})
            assert resp.status_code == 401
            assert resp.json()["error"]["code"] == "REFRESH_TOKEN_REVOKED"

        # Request another token, backdate expires_at past 30m, and verify rejection
        req2 = await client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "pg-reset@example.ie"},
        )
        assert req2.status_code == 202

        async with engine.begin() as conn:
            encrypted_token2 = await conn.scalar(
                text(
                    "SELECT payload->>'encrypted_reset_token' FROM outbox_jobs "
                    "WHERE job_type = 'EMAIL_PASSWORD_RESET' ORDER BY created_at DESC LIMIT 1"
                )
            )
            raw_token2 = decrypt_outbox_secret(
                str(encrypted_token2),
                key=migrated_db.outbox_encryption_key,
                associated_data=f"password_reset:{user_id}",
            )
            await conn.execute(
                text(
                    "UPDATE password_reset_tokens SET expires_at = now() - interval '1 minute' "
                    "WHERE token_hash = :h"
                ),
                {"h": hash_token_sha256(raw_token2)},
            )

        expired_confirm = await client.post(
            "/api/v1/auth/password-reset/confirm",
            json={"token": raw_token2, "new_password": "ShouldNotWork123!"},
        )
        assert expired_confirm.status_code == 401
        assert expired_confirm.json()["error"]["code"] == "INVALID_RESET_TOKEN"

        # Old password fails, new password works
        assert (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "pg-reset@example.ie", "password": "InitialPassword123!"},
            )
        ).status_code == 401
        assert (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "pg-reset@example.ie", "password": "ResetNewPassword999!"},
            )
        ).status_code == 200


@pytest.mark.integration
async def test_postgres_rate_limiter_concurrent_atomic_check_and_no_partial_consumption(
    migrated_db: Settings,
) -> None:
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)

    # Two distinct limiter instances simulate separate API processes sharing PostgreSQL.
    limiter_worker_a = PostgresSlidingWindowRateLimiter(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        max_requests=3,
        window_seconds=900,
    )
    limiter_worker_b = PostgresSlidingWindowRateLimiter(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        max_requests=3,
        window_seconds=900,
    )

    try:
        # 1. Exhaust email bucket across two separate worker instances
        for idx, limiter in enumerate((limiter_worker_a, limiter_worker_b, limiter_worker_a)):
            await limiter.check_and_consume(
                [f"pw_reset:ip:10.1.0.{idx}", "pw_reset:email:victim@example.ie"]
            )

        # 2. A fresh IP targeting the exhausted email must fail WITHOUT consuming the IP bucket
        with pytest.raises(RateLimitExceededError):
            await limiter_worker_b.check_and_consume(
                ["pw_reset:ip:10.1.0.99", "pw_reset:email:victim@example.ie"]
            )

        async with engine.connect() as conn:
            fresh_ip_count = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM rate_limit_events "
                    "WHERE bucket_key = 'pw_reset:ip:10.1.0.99'"
                )
            )
            assert fresh_ip_count == 0

        # 3. Concurrent race: 8 parallel checks against max_requests=3 allow strictly 3
        race_results = await asyncio.gather(
            *[
                (limiter_worker_a if i % 2 == 0 else limiter_worker_b).check_and_consume(
                    ["pw_reset:ip:10.2.0.1", "pw_reset:email:race@example.ie"]
                )
                for i in range(8)
            ],
            return_exceptions=True,
        )
        allowed_count = sum(1 for res in race_results if res is None)
        rejected_count = sum(1 for res in race_results if isinstance(res, RateLimitExceededError))
        assert allowed_count == 3
        assert rejected_count == 5

        async with engine.connect() as conn:
            ip_race_count = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM rate_limit_events "
                    "WHERE bucket_key = 'pw_reset:ip:10.2.0.1'"
                )
            )
            email_race_count = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM rate_limit_events "
                    "WHERE bucket_key = 'pw_reset:email:race@example.ie'"
                )
            )
            assert ip_race_count == 3
            assert email_race_count == 3

        # 4. Verify HTTP endpoint enforces PostgreSQL-backed rate limit across app instances
        limited_settings = Settings(
            app_env=migrated_db.app_env,
            database_url=migrated_db.database_url,
            password_reset_rate_limit_requests=2,
            password_reset_rate_limit_window_seconds=900,
        )
        app1 = create_app(limited_settings)
        app2 = create_app(limited_settings)
        async with (
            app1.router.lifespan_context(app1),
            app2.router.lifespan_context(app2),
            AsyncClient(transport=ASGITransport(app=app1), base_url="http://testserver") as c1,
            AsyncClient(transport=ASGITransport(app=app2), base_url="http://testserver") as c2,
        ):
            r1 = await c1.post(
                "/api/v1/auth/password-reset/request",
                json={"email": "http-limit-a@example.ie"},
            )
            r2 = await c2.post(
                "/api/v1/auth/password-reset/request",
                json={"email": "http-limit-b@example.ie"},
            )
            r3 = await c1.post(
                "/api/v1/auth/password-reset/request",
                json={"email": "http-limit-c@example.ie"},
            )
            assert r1.status_code == 202
            assert r2.status_code == 202
            assert r3.status_code == 429
            assert r3.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_login_rate_limiter_throttles_across_postgres_instances(
    migrated_db: Settings,
) -> None:
    limited_settings = Settings(
        app_env=migrated_db.app_env,
        database_url=migrated_db.database_url,
        login_rate_limit_requests=2,
        login_rate_limit_window_seconds=900,
    )
    app1 = create_app(limited_settings)
    app2 = create_app(limited_settings)

    async with (
        app1.router.lifespan_context(app1),
        app2.router.lifespan_context(app2),
        AsyncClient(transport=ASGITransport(app=app1), base_url="http://testserver") as c1,
        AsyncClient(transport=ASGITransport(app=app2), base_url="http://testserver") as c2,
    ):
        r1 = await c1.post(
            "/api/v1/auth/login",
            json={"email": "login-throttle-a@example.ie", "password": "BadPassword123!"},
        )
        r2 = await c2.post(
            "/api/v1/auth/login",
            json={"email": "login-throttle-b@example.ie", "password": "BadPassword123!"},
        )
        r3 = await c1.post(
            "/api/v1/auth/login",
            json={"email": "login-throttle-c@example.ie", "password": "BadPassword123!"},
        )
        assert r1.status_code == 401
        assert r2.status_code == 401
        assert r3.status_code == 429
        assert r3.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"

        # Verify password-reset quota uses an independent key prefix
        reset_resp = await c1.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "login-throttle-a@example.ie"},
        )
        assert reset_resp.status_code == 202


@pytest.mark.integration
async def test_rate_limit_maintenance_purges_stale_events_in_bounded_batches_in_postgres(
    migrated_db: Settings,
) -> None:
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    stale_ts = now - timedelta(hours=2)
    active_ts = now - timedelta(minutes=1)

    try:
        async with engine.begin() as conn:
            for idx in range(5):
                await conn.execute(
                    text(
                        "INSERT INTO rate_limit_events (id, bucket_key, created_at) "
                        "VALUES (:id, :key, :created_at)"
                    ),
                    {
                        "id": uuid4(),
                        "key": f"login:ip:stale-{idx}",
                        "created_at": stale_ts + timedelta(seconds=idx),
                    },
                )
            for idx in range(2):
                await conn.execute(
                    text(
                        "INSERT INTO rate_limit_events (id, bucket_key, created_at) "
                        "VALUES (:id, :key, :created_at)"
                    ),
                    {
                        "id": uuid4(),
                        "key": f"pw_reset:email:active-{idx}@example.ie",
                        "created_at": active_ts,
                    },
                )

        limiter = PostgresSlidingWindowRateLimiter(
            uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
            max_requests=5,
            window_seconds=900,
            clock=lambda: now,
        )
        first_batch_deleted = await limiter.purge_expired_events(batch_size=2)
        assert first_batch_deleted == 2

        remaining_deleted = await purge_stale_rate_limit_events(
            session_factory=session_factory,
            settings=migrated_db,
            batch_size=2,
            max_batches=10,
            clock=lambda: now,
        )
        assert remaining_deleted == 3

        async with engine.connect() as conn:
            total_rows = await conn.scalar(text("SELECT COUNT(*) FROM rate_limit_events"))
            stale_rows = await conn.scalar(
                text("SELECT COUNT(*) FROM rate_limit_events WHERE created_at <= :cutoff"),
                {"cutoff": now - timedelta(minutes=15)},
            )
            assert total_rows == 2
            assert stale_rows == 0
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_postgres_proxy_trust_boundary_prevents_xff_spoofing_and_bff_lockout(
    migrated_db: Settings,
) -> None:
    trusted_settings = Settings(
        app_env=migrated_db.app_env,
        app_debug=False,
        database_url=migrated_db.database_url,
        login_rate_limit_requests=2,
        login_rate_limit_window_seconds=900,
        trusted_proxy_ips="127.0.0.1,10.0.0.0/8",
    )
    app = create_app(trusted_settings)
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app, client=("198.51.100.77", 50001)),
            base_url="http://testserver",
        ) as untrusted_client:
            for idx, fake_ip in enumerate(("203.0.113.201", "203.0.113.202")):
                res = await untrusted_client.post(
                    "/api/v1/auth/login",
                    json={"email": f"spoof-{idx}@example.ie", "password": "WrongPassword123!"},
                    headers={"X-Forwarded-For": fake_ip},
                )
                assert res.status_code == 401
            spoof_blocked = await untrusted_client.post(
                "/api/v1/auth/login",
                json={"email": "spoof-2@example.ie", "password": "WrongPassword123!"},
                headers={"X-Forwarded-For": "203.0.113.203"},
            )
            assert spoof_blocked.status_code == 429

        async with AsyncClient(
            transport=ASGITransport(app=app, client=("127.0.0.1", 50002)),
            base_url="http://testserver",
        ) as bff_client:
            for idx in range(2):
                res = await bff_client.post(
                    "/api/v1/auth/login",
                    json={"email": f"real-a-{idx}@example.ie", "password": "WrongPassword123!"},
                    headers={"X-Forwarded-For": "203.0.113.150, 10.0.1.9"},
                )
                assert res.status_code == 401
            assert (
                await bff_client.post(
                    "/api/v1/auth/login",
                    json={"email": "real-a-2@example.ie", "password": "WrongPassword123!"},
                    headers={"X-Forwarded-For": "203.0.113.150, 10.0.1.9"},
                )
            ).status_code == 429

            other_customer = await bff_client.post(
                "/api/v1/auth/login",
                json={"email": "real-b-0@example.ie", "password": "WrongPassword123!"},
                headers={"X-Forwarded-For": "203.0.113.151, 10.0.1.9"},
            )
            assert other_customer.status_code == 401
