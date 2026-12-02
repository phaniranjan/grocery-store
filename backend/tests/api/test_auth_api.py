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


class _MemoryCustomerRepo:
    def __init__(self, profiles: dict[UUID, CustomerProfileModel]) -> None:
        self._profiles = profiles

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        self._profiles[profile.user_id] = profile
        return profile

    async def get_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        return self._profiles.get(user_id)


def _create_test_client() -> tuple[AsyncClient, dict[str, UserModel]]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    users: dict[str, UserModel] = {}
    tokens: list[RefreshTokenModel] = []
    profiles: dict[UUID, CustomerProfileModel] = {}

    service = AuthService(
        uow_factory=lambda: _ApiFakeUoW(),  # type: ignore[arg-type,return-value]
        settings=settings,
        password_hasher=PasswordHasher(),
        auth_repo_factory=lambda _s: _MemoryAuthRepo(users, tokens),
        customer_repo_factory=lambda _s: _MemoryCustomerRepo(profiles),
        clock=lambda: datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
    )
    app.dependency_overrides[get_auth_service] = lambda: service
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
    return client, users


@pytest.mark.api
async def test_auth_register_and_login_http_contract() -> None:
    client, users = _create_test_client()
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
    client, _ = _create_test_client()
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
