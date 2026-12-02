import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.database import create_session_factory
from app.core.exceptions import AuthenticationError
from app.core.security import (
    PasswordHasher,
    UserRole,
    create_access_token,
    hash_token_sha256,
)
from app.core.uow import SqlAlchemyUnitOfWork
from app.main import create_app
from app.modules.auth.dependencies import (
    require_admin,
    require_picker_staff,
    require_store_manager,
)
from app.modules.auth.models import PasswordResetTokenModel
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
            raw_token = str(outbox_row.payload["reset_token"])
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
            raw_token2 = await conn.scalar(
                text(
                    "SELECT payload->>'reset_token' FROM outbox_jobs "
                    "WHERE job_type = 'EMAIL_PASSWORD_RESET' ORDER BY created_at DESC LIMIT 1"
                )
            )
            await conn.execute(
                text(
                    "UPDATE password_reset_tokens SET expires_at = now() - interval '1 minute' "
                    "WHERE token_hash = :h"
                ),
                {"h": hash_token_sha256(str(raw_token2))},
            )

        expired_confirm = await client.post(
            "/api/v1/auth/password-reset/confirm",
            json={"token": str(raw_token2), "new_password": "ShouldNotWork123!"},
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
