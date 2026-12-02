import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID

import pytest
from app.config import Settings
from app.core.database import create_db_engine, create_session_factory
from app.core.exceptions import AuthenticationError, ConflictError
from app.core.security import PasswordHasher, decode_access_token, hash_token_sha256
from app.core.uow import SqlAlchemyUnitOfWork
from app.main import create_app
from app.modules.auth.models import RefreshTokenModel, UserModel
from app.modules.auth.repository import SqlAlchemyAuthRepository
from app.modules.auth.schemas import AuthTokenResponse, RefreshRequest, RegisterRequest
from app.modules.auth.service import AuthService
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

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
    """Upgrade schema cleanly before running PostgreSQL 16 auth integration tests."""
    _run_alembic("downgrade", "base")
    _run_alembic("upgrade", "head")
    try:
        yield Settings()
    finally:
        _run_alembic("downgrade", "base")


@pytest.mark.integration
async def test_register_and_login_persist_user_profile_and_hashed_refresh_token_in_postgres(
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
                "email": "Eimear.OSullivan@Example.IE",
                "password": "DublinGroceryPass123!",
                "first_name": "Eimear",
                "last_name": "O'Sullivan",
                "phone": "+353879998877",
                "marketing_opt_in": True,
            },
        )
        assert reg_resp.status_code == 201
        reg_data = reg_resp.json()
        user_id = UUID(reg_data["user"]["id"])

        dup_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "eimear.osullivan@example.ie",
                "password": "DublinGroceryPass123!",
                "first_name": "Eimear",
                "last_name": "O'Sullivan",
                "phone": "+353879998877",
            },
        )
        assert dup_resp.status_code == 409

        login_resp = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "eimear.osullivan@example.ie",
                "password": "DublinGroceryPass123!",
            },
        )
        assert login_resp.status_code == 200
        login_data = login_resp.json()

        claims = decode_access_token(login_data["access_token"], settings=migrated_db)
        assert claims.sub == str(user_id)

        engine = app.state.db_engine
        async with engine.connect() as conn:
            user_row = (
                await conn.execute(
                    text("SELECT email, role, is_active FROM users WHERE id = :id"),
                    {"id": user_id},
                )
            ).one()
            assert user_row.email == "eimear.osullivan@example.ie"
            assert user_row.role == "CUSTOMER"
            assert user_row.is_active is True

            profile_row = (
                await conn.execute(
                    text(
                        "SELECT first_name, last_name, phone, marketing_opt_in "
                        "FROM customer_profiles WHERE user_id = :id"
                    ),
                    {"id": user_id},
                )
            ).one()
            assert profile_row.first_name == "Eimear"
            assert profile_row.marketing_opt_in is True

            hashes = set(
                (
                    await conn.scalars(
                        text("SELECT token_hash FROM refresh_tokens WHERE user_id = :id"),
                        {"id": user_id},
                    )
                ).all()
            )
            assert hash_token_sha256(reg_data["refresh_token"]) in hashes
            assert hash_token_sha256(login_data["refresh_token"]) in hashes

            # Deactivated account cannot log in
            await conn.execute(
                text("UPDATE users SET is_active = FALSE WHERE id = :id"),
                {"id": user_id},
            )
            await conn.commit()

        disabled_resp = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "eimear.osullivan@example.ie",
                "password": "DublinGroceryPass123!",
            },
        )
        assert disabled_resp.status_code == 401
        assert disabled_resp.json()["error"]["code"] == "INACTIVE_ACCOUNT"


@pytest.mark.integration
async def test_register_rolls_back_user_atomically_if_profile_creation_fails_in_postgres(
    migrated_db: Settings,
) -> None:
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)

    class _FailingProfileRepo:
        def __init__(self, _session: object) -> None:
            pass

        async def add_profile(self, _profile: object) -> object:
            raise RuntimeError("Simulated DB failure mid-registration")

        async def get_by_user_id(self, _user_id: UUID) -> None:
            return None

    service = AuthService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        settings=migrated_db,
        password_hasher=PasswordHasher(),
        customer_repo_factory=_FailingProfileRepo,  # type: ignore[arg-type]
    )

    try:
        with pytest.raises(RuntimeError, match="Simulated DB failure mid-registration"):
            await service.register(
                RegisterRequest(
                    email="atomic-rollback@example.ie",
                    password="DublinGroceryPass123!",
                    first_name="Sean",
                    last_name="Murphy",
                    phone="+353871234567",
                )
            )

        async with engine.connect() as conn:
            count = await conn.scalar(
                text("SELECT COUNT(*) FROM users WHERE email = 'atomic-rollback@example.ie'")
            )
            assert count == 0
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_concurrent_duplicate_registrations_enforce_unique_email_in_postgres(
    migrated_db: Settings,
) -> None:
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    pre_insert_barrier = asyncio.Barrier(2)

    class _SynchronizedAuthRepo(SqlAlchemyAuthRepository):
        def __init__(self, session: AsyncSession) -> None:
            super().__init__(session)

        async def get_user_by_email(self, email: str) -> UserModel | None:
            existing = await super().get_user_by_email(email)
            # Synchronize both concurrent transactions past the pre-insert check so they
            # race directly against PostgreSQL's uq_users_email unique constraint.
            await asyncio.wait_for(pre_insert_barrier.wait(), timeout=10.0)
            return existing

    service = AuthService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        settings=migrated_db,
        password_hasher=PasswordHasher(),
        auth_repo_factory=_SynchronizedAuthRepo,
    )
    payload = RegisterRequest(
        email="concurrent-race@example.ie",
        password="DublinGroceryPass123!",
        first_name="Aoife",
        last_name="Brennan",
        phone="+353871234568",
    )

    try:
        results = await asyncio.gather(
            service.register(payload),
            service.register(payload),
            return_exceptions=True,
        )

        successes = [item for item in results if isinstance(item, AuthTokenResponse)]
        conflicts = [item for item in results if isinstance(item, ConflictError)]
        assert len(successes) == 1
        assert len(conflicts) == 1
        assert conflicts[0].code == "EMAIL_ALREADY_REGISTERED"

        async with engine.connect() as conn:
            users_count = await conn.scalar(
                text("SELECT COUNT(*) FROM users WHERE email = 'concurrent-race@example.ie'")
            )
            profiles_count = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM customer_profiles cp "
                    "JOIN users u ON u.id = cp.user_id "
                    "WHERE u.email = 'concurrent-race@example.ie'"
                )
            )
            tokens_count = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM refresh_tokens rt "
                    "JOIN users u ON u.id = rt.user_id "
                    "WHERE u.email = 'concurrent-race@example.ie'"
                )
            )
            assert users_count == 1
            assert profiles_count == 1
            assert tokens_count == 1
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_refresh_rotation_replay_family_revocation_expired_and_logout_in_postgres(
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
                "email": "pg-refresh@example.ie",
                "password": "DublinGroceryPass123!",
                "first_name": "Ciara",
                "last_name": "Nolan",
                "phone": "+353871234569",
            },
        )
        assert reg_resp.status_code == 201
        t1 = reg_resp.json()["refresh_token"]
        user_id = UUID(reg_resp.json()["user"]["id"])

        # Rotate T1 -> T2
        rot_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": t1})
        assert rot_resp.status_code == 200
        t2 = rot_resp.json()["refresh_token"]
        access2 = rot_resp.json()["access_token"]
        assert t2 != t1

        engine = app.state.db_engine
        async with engine.connect() as conn:
            t1_row = (
                await conn.execute(
                    text(
                        "SELECT id, family_id, revoked_at, replaced_by_id "
                        "FROM refresh_tokens WHERE token_hash = :h"
                    ),
                    {"h": hash_token_sha256(t1)},
                )
            ).one()
            t2_row = (
                await conn.execute(
                    text(
                        "SELECT id, family_id, revoked_at FROM refresh_tokens WHERE token_hash = :h"
                    ),
                    {"h": hash_token_sha256(t2)},
                )
            ).one()
            assert t1_row.revoked_at is not None
            assert t1_row.replaced_by_id == t2_row.id
            assert t1_row.family_id == t2_row.family_id
            assert t2_row.revoked_at is None
            family_id = t1_row.family_id

        # Replay already-rotated T1 -> 401 and entire family revoked in PostgreSQL
        replay_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": t1})
        assert replay_resp.status_code == 401
        assert replay_resp.json()["error"]["code"] == "REFRESH_TOKEN_REVOKED"

        async with engine.connect() as conn:
            active_in_family = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM refresh_tokens "
                    "WHERE family_id = :fid AND revoked_at IS NULL"
                ),
                {"fid": family_id},
            )
            assert active_in_family == 0

        t2_after_replay = await client.post("/api/v1/auth/refresh", json={"refresh_token": t2})
        assert t2_after_replay.status_code == 401
        assert t2_after_replay.json()["error"]["code"] == "REFRESH_TOKEN_REVOKED"

        # Fresh login, verify Bearer logout revokes session, and verify expired token rejection
        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": "pg-refresh@example.ie", "password": "DublinGroceryPass123!"},
        )
        assert login_resp.status_code == 200
        t3 = login_resp.json()["refresh_token"]

        logout_resp = await client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": t3},
            headers={"Authorization": f"Bearer {access2}"},
        )
        assert logout_resp.status_code == 204

        repeat_logout_resp = await client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": t3},
            headers={"Authorization": f"Bearer {access2}"},
        )
        assert repeat_logout_resp.status_code == 204

        unknown_logout_resp = await client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": "nonexistent-pg-token"},
            headers={"Authorization": f"Bearer {access2}"},
        )
        assert unknown_logout_resp.status_code == 401
        assert unknown_logout_resp.json()["error"]["code"] == "INVALID_REFRESH_TOKEN"

        t3_after_logout = await client.post("/api/v1/auth/refresh", json={"refresh_token": t3})
        assert t3_after_logout.status_code == 401
        assert t3_after_logout.json()["error"]["code"] == "REFRESH_TOKEN_REVOKED"

        login2_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": "pg-refresh@example.ie", "password": "DublinGroceryPass123!"},
        )
        t4 = login2_resp.json()["refresh_token"]
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE refresh_tokens SET expires_at = now() - interval '1 minute' "
                    "WHERE user_id = :uid AND token_hash = :h"
                ),
                {"uid": user_id, "h": hash_token_sha256(t4)},
            )

        expired_logout_resp = await client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": t4},
            headers={"Authorization": f"Bearer {access2}"},
        )
        assert expired_logout_resp.status_code == 401
        assert expired_logout_resp.json()["error"]["code"] == "REFRESH_TOKEN_EXPIRED"

        expired_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": t4})
        assert expired_resp.status_code == 401
        assert expired_resp.json()["error"]["code"] == "REFRESH_TOKEN_EXPIRED"


@pytest.mark.integration
async def test_concurrent_refresh_attempts_serialize_and_revoke_family_in_postgres(
    migrated_db: Settings,
) -> None:
    engine = create_db_engine(migrated_db)
    session_factory = create_session_factory(engine)
    pre_lock_barrier = asyncio.Barrier(2)

    class _ContendedRefreshRepo(SqlAlchemyAuthRepository):
        async def get_refresh_token_by_hash(
            self,
            token_hash: str,
            *,
            for_update: bool = False,
        ) -> RefreshTokenModel | None:
            # Synchronize two concurrent refresh calls right before acquiring SELECT ... FOR UPDATE.
            await asyncio.wait_for(pre_lock_barrier.wait(), timeout=10.0)
            return await super().get_refresh_token_by_hash(token_hash, for_update=for_update)

    plain_service = AuthService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        settings=migrated_db,
        password_hasher=PasswordHasher(),
    )
    contended_service = AuthService(
        uow_factory=lambda: SqlAlchemyUnitOfWork(session_factory),
        settings=migrated_db,
        password_hasher=PasswordHasher(),
        auth_repo_factory=_ContendedRefreshRepo,
    )

    try:
        reg = await plain_service.register(
            RegisterRequest(
                email="concurrent-refresh@example.ie",
                password="DublinGroceryPass123!",
                first_name="Eoin",
                last_name="Byrne",
                phone="+353871234570",
            )
        )

        results = await asyncio.gather(
            contended_service.refresh(RefreshRequest(refresh_token=reg.refresh_token)),
            contended_service.refresh(RefreshRequest(refresh_token=reg.refresh_token)),
            return_exceptions=True,
        )

        successes = [item for item in results if isinstance(item, AuthTokenResponse)]
        failures = [item for item in results if isinstance(item, AuthenticationError)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert failures[0].code == "REFRESH_TOKEN_REVOKED"

        # Losing concurrent transaction detected replay after winner committed and revoked family.
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text("SELECT revoked_at FROM refresh_tokens WHERE user_id = :uid"),
                    {"uid": reg.user.id},
                )
            ).all()
            assert len(rows) == 2
            assert all(row.revoked_at is not None for row in rows)

        with pytest.raises(AuthenticationError) as post_race_exc:
            await plain_service.refresh(RefreshRequest(refresh_token=successes[0].refresh_token))
        assert post_race_exc.value.code == "REFRESH_TOKEN_REVOKED"
    finally:
        await engine.dispose()
