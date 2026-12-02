from datetime import UTC, datetime
from types import TracebackType
from uuid import UUID

import pytest
from app.config import Settings
from app.core.exceptions import ConflictError
from app.core.security import PasswordHasher, UserRole
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import RefreshTokenModel, UserModel
from app.modules.auth.service import AuthService
from app.modules.customers.models import CustomerProfileModel
from httpx import ASGITransport, AsyncClient


class _ApiFakeUoW:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False

    async def __aenter__(self) -> "_ApiFakeUoW":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        return None

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        return None


class _MemoryAuthRepo:
    def __init__(self, users: dict[str, UserModel], tokens: list[RefreshTokenModel]) -> None:
        self._users = users
        self._tokens = tokens

    async def get_user_by_email(self, email: str) -> UserModel | None:
        return self._users.get(email)

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None:
        for user in self._users.values():
            if user.id == user_id:
                return user
        return None

    async def add_user(self, user: UserModel) -> UserModel:
        if user.email in self._users:
            raise ConflictError("Duplicate email", code="EMAIL_ALREADY_REGISTERED")
        self._users[user.email] = user
        return user

    async def add_refresh_token(self, token: RefreshTokenModel) -> RefreshTokenModel:
        self._tokens.append(token)
        return token

    async def get_refresh_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> RefreshTokenModel | None:
        _ = for_update
        for token in self._tokens:
            if token.token_hash == token_hash:
                return token
        return None

    async def revoke_refresh_token_family(
        self,
        family_id: UUID,
        *,
        revoked_at: datetime,
    ) -> None:
        for token in self._tokens:
            if token.family_id == family_id and token.revoked_at is None:
                token.revoked_at = revoked_at

    async def revoke_all_user_refresh_tokens(
        self,
        user_id: UUID,
        *,
        revoked_at: datetime,
    ) -> None:
        for token in self._tokens:
            if token.user_id == user_id and token.revoked_at is None:
                token.revoked_at = revoked_at


class _MemoryCustomerRepo:
    def __init__(self, profiles: dict[UUID, CustomerProfileModel]) -> None:
        self._profiles = profiles

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        self._profiles[profile.user_id] = profile
        return profile

    async def get_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        return self._profiles.get(user_id)


def _create_test_client() -> tuple[
    AsyncClient,
    dict[str, UserModel],
    list[RefreshTokenModel],
    list[datetime],
]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    users: dict[str, UserModel] = {}
    tokens: list[RefreshTokenModel] = []
    profiles: dict[UUID, CustomerProfileModel] = {}
    clock_box = [datetime.now(UTC)]

    service = AuthService(
        uow_factory=lambda: _ApiFakeUoW(),  # type: ignore[arg-type,return-value]
        settings=settings,
        password_hasher=PasswordHasher(),
        auth_repo_factory=lambda _s: _MemoryAuthRepo(users, tokens),
        customer_repo_factory=lambda _s: _MemoryCustomerRepo(profiles),
        clock=lambda: clock_box[0],
    )
    app.dependency_overrides[get_auth_service] = lambda: service
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
    return client, users, tokens, clock_box


@pytest.mark.api
async def test_auth_register_and_login_http_contract() -> None:
    client, users, _tokens, _clock = _create_test_client()
    async with client:
        register_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "Conor@Example.IE",
                "password": "SuperSecurePassword1!",
                "first_name": "Conor",
                "last_name": "Walsh",
                "phone": "+353871234567",
            },
            headers={"X-Request-ID": "req-auth-register-1"},
        )
        assert register_resp.status_code == 201
        assert register_resp.headers["X-Request-ID"] == "req-auth-register-1"
        body = register_resp.json()
        assert body["token_type"] == "bearer"
        assert body["expires_in"] == 900
        assert body["access_token"]
        assert body["refresh_token"]
        assert body["user"]["email"] == "conor@example.ie"
        assert body["user"]["role"] == UserRole.CUSTOMER.value
        assert "password_hash" not in body["user"]

        duplicate_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "conor@example.ie",
                "password": "SuperSecurePassword1!",
                "first_name": "Conor",
                "last_name": "Walsh",
                "phone": "+353871234567",
            },
        )
        assert duplicate_resp.status_code == 409
        assert duplicate_resp.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"

        login_resp = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "CONOR@example.ie",
                "password": "SuperSecurePassword1!",
            },
        )
        assert login_resp.status_code == 200
        assert login_resp.json()["user"]["email"] == "conor@example.ie"

        bad_login_resp = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "conor@example.ie",
                "password": "WrongPassword123!",
            },
        )
        assert bad_login_resp.status_code == 401
        assert bad_login_resp.json()["error"]["code"] == "INVALID_CREDENTIALS"

        users["conor@example.ie"].is_active = False
        inactive_resp = await client.post(
            "/api/v1/auth/login",
            json={
                "email": "conor@example.ie",
                "password": "SuperSecurePassword1!",
            },
        )
        assert inactive_resp.status_code == 401
        assert inactive_resp.json()["error"]["code"] == "INACTIVE_ACCOUNT"


@pytest.mark.api
async def test_auth_register_rejects_short_password_and_invalid_email() -> None:
    client, _users, _tokens, _clock = _create_test_client()
    async with client:
        resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "not-an-email",
                "password": "short",
                "first_name": "A",
                "last_name": "B",
                "phone": "+353871234567",
            },
        )
        assert resp.status_code == 422


@pytest.mark.api
async def test_auth_refresh_rotation_replay_revocation_and_logout_http_contract() -> None:
    client, _users, tokens, clock_box = _create_test_client()
    async with client:
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "refresh@example.ie",
                "password": "SuperSecurePassword1!",
                "first_name": "Fionn",
                "last_name": "Ryan",
                "phone": "+353871234567",
            },
        )
        assert reg_resp.status_code == 201
        t1 = reg_resp.json()["refresh_token"]
        access1 = reg_resp.json()["access_token"]

        # Valid single-use rotation
        rot_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": t1})
        assert rot_resp.status_code == 200
        t2 = rot_resp.json()["refresh_token"]
        assert t2 != t1

        # Replaying old rotated token revokes entire family (401 REFRESH_TOKEN_REVOKED)
        replay_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": t1})
        assert replay_resp.status_code == 401
        assert replay_resp.json()["error"]["code"] == "REFRESH_TOKEN_REVOKED"

        # Compromised child token t2 is now also rejected
        child_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": t2})
        assert child_resp.status_code == 401
        assert child_resp.json()["error"]["code"] == "REFRESH_TOKEN_REVOKED"

        # Unknown / blank refresh tokens
        unknown_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": "unknown"})
        assert unknown_resp.status_code == 401
        assert unknown_resp.json()["error"]["code"] == "INVALID_REFRESH_TOKEN"

        blank_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": "   "})
        assert blank_resp.status_code == 422

        # Fresh login + logout requires Bearer token and revokes active family
        login_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": "refresh@example.ie", "password": "SuperSecurePassword1!"},
        )
        assert login_resp.status_code == 200
        t3 = login_resp.json()["refresh_token"]

        unauth_logout = await client.post("/api/v1/auth/logout", json={"refresh_token": t3})
        assert unauth_logout.status_code == 401
        assert unauth_logout.json()["error"]["code"] == "MISSING_ACCESS_TOKEN"

        logout_resp = await client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": t3},
            headers={"Authorization": f"Bearer {access1}"},
        )
        assert logout_resp.status_code == 204

        # Repeating logout for the same already-revoked non-expired token is idempotent
        repeat_logout_resp = await client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": t3},
            headers={"Authorization": f"Bearer {access1}"},
        )
        assert repeat_logout_resp.status_code == 204

        unknown_logout_resp = await client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": "unknown-session-token"},
            headers={"Authorization": f"Bearer {access1}"},
        )
        assert unknown_logout_resp.status_code == 401
        assert unknown_logout_resp.json()["error"]["code"] == "INVALID_REFRESH_TOKEN"

        after_logout = await client.post("/api/v1/auth/refresh", json={"refresh_token": t3})
        assert after_logout.status_code == 401
        assert after_logout.json()["error"]["code"] == "REFRESH_TOKEN_REVOKED"

        # Expired unrevoked token rejected on both /refresh and /logout
        login2_resp = await client.post(
            "/api/v1/auth/login",
            json={"email": "refresh@example.ie", "password": "SuperSecurePassword1!"},
        )
        t4 = login2_resp.json()["refresh_token"]
        tokens[-1].expires_at = clock_box[0]
        expired_logout_resp = await client.post(
            "/api/v1/auth/logout",
            json={"refresh_token": t4},
            headers={"Authorization": f"Bearer {access1}"},
        )
        assert expired_logout_resp.status_code == 401
        assert expired_logout_resp.json()["error"]["code"] == "REFRESH_TOKEN_EXPIRED"

        expired_resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": t4})
        assert expired_resp.status_code == 401
        assert expired_resp.json()["error"]["code"] == "REFRESH_TOKEN_EXPIRED"
