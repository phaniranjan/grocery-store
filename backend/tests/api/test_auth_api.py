from datetime import UTC, datetime
from types import TracebackType
from uuid import UUID

import pytest
from app.config import Settings
from app.core.exceptions import ConflictError
from app.core.security import PasswordHasher, UserRole, decrypt_outbox_secret
from app.main import create_app
from app.modules.auth.dependencies import (
    get_auth_service,
    get_login_rate_limiter,
    get_password_reset_confirm_rate_limiter,
    get_password_reset_rate_limiter,
    get_register_rate_limiter,
)
from app.modules.auth.models import PasswordResetTokenModel, RefreshTokenModel, UserModel
from app.modules.auth.rate_limiter import InMemorySlidingWindowRateLimiter
from app.modules.auth.service import AuthService
from app.modules.customers.models import CustomerAddressModel, CustomerProfileModel
from app.modules.notifications.models import OutboxJobModel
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
    def __init__(
        self,
        users: dict[str, UserModel],
        tokens: list[RefreshTokenModel],
        reset_tokens: list[PasswordResetTokenModel],
    ) -> None:
        self._users = users
        self._tokens = tokens
        self._reset_tokens = reset_tokens

    async def get_user_by_email(self, email: str) -> UserModel | None:
        return self._users.get(email)

    async def get_user_by_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> UserModel | None:
        _ = for_update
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

    async def add_password_reset_token(
        self,
        token: PasswordResetTokenModel,
    ) -> PasswordResetTokenModel:
        self._reset_tokens.append(token)
        return token

    async def get_password_reset_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> PasswordResetTokenModel | None:
        _ = for_update
        for token in self._reset_tokens:
            if token.token_hash == token_hash:
                return token
        return None


class _MemoryOutboxRepo:
    def __init__(self, jobs: list[OutboxJobModel]) -> None:
        self._jobs = jobs

    async def add_job(self, job: OutboxJobModel) -> OutboxJobModel:
        self._jobs.append(job)
        return job


class _MemoryCustomerRepo:
    def __init__(self, profiles: dict[UUID, CustomerProfileModel]) -> None:
        self._profiles = profiles

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        self._profiles[profile.user_id] = profile
        return profile

    async def get_by_user_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> CustomerProfileModel | None:
        _ = for_update
        return self._profiles.get(user_id)

    async def list_addresses(self, customer_id: UUID) -> list[CustomerAddressModel]:
        _ = customer_id
        return []

    async def get_address_by_id(
        self,
        address_id: UUID,
        *,
        customer_id: UUID,
        for_update: bool = False,
    ) -> CustomerAddressModel | None:
        _ = (address_id, customer_id, for_update)
        return None

    async def add_address(self, address: CustomerAddressModel) -> CustomerAddressModel:
        return address

    async def delete_address(self, address: CustomerAddressModel) -> None:
        _ = address

    async def clear_default_address(self, customer_id: UUID) -> None:
        _ = customer_id

    async def delete_all_addresses(self, customer_id: UUID) -> int:
        _ = customer_id
        return 0

    async def has_active_orders(self, customer_id: UUID) -> bool:
        _ = customer_id
        return False

    async def delete_user_device_tokens(self, user_id: UUID) -> None:
        _ = user_id

    async def mask_delivery_fulfilments_pii(self, customer_id: UUID, *, masked_at: datetime) -> int:
        _ = (customer_id, masked_at)
        return 0


def _create_test_client(
    *,
    rate_limit_requests: int = 5,
    login_rate_limit_requests: int = 10,
    register_rate_limit_requests: int = 10,
    password_reset_confirm_rate_limit_requests: int = 10,
) -> tuple[
    AsyncClient,
    dict[str, UserModel],
    list[RefreshTokenModel],
    list[datetime],
    list[OutboxJobModel],
    InMemorySlidingWindowRateLimiter,
]:
    settings = Settings(
        app_env="test",
        password_reset_rate_limit_requests=rate_limit_requests,
        login_rate_limit_requests=login_rate_limit_requests,
        register_rate_limit_requests=register_rate_limit_requests,
        password_reset_confirm_rate_limit_requests=password_reset_confirm_rate_limit_requests,
    )
    app = create_app(settings)
    users: dict[str, UserModel] = {}
    tokens: list[RefreshTokenModel] = []
    reset_tokens: list[PasswordResetTokenModel] = []
    outbox_jobs: list[OutboxJobModel] = []
    profiles: dict[UUID, CustomerProfileModel] = {}
    clock_box = [datetime.now(UTC)]
    rate_limiter = InMemorySlidingWindowRateLimiter(
        max_requests=settings.password_reset_rate_limit_requests,
        window_seconds=settings.password_reset_rate_limit_window_seconds,
        clock=lambda: clock_box[0],
    )
    login_rate_limiter = InMemorySlidingWindowRateLimiter(
        max_requests=settings.login_rate_limit_requests,
        window_seconds=settings.login_rate_limit_window_seconds,
        clock=lambda: clock_box[0],
        error_message="Too many login attempts. Try again later.",
    )
    register_rate_limiter = InMemorySlidingWindowRateLimiter(
        max_requests=settings.register_rate_limit_requests,
        window_seconds=settings.register_rate_limit_window_seconds,
        clock=lambda: clock_box[0],
        error_message="Too many registration attempts. Try again later.",
    )
    confirm_rate_limiter = InMemorySlidingWindowRateLimiter(
        max_requests=settings.password_reset_confirm_rate_limit_requests,
        window_seconds=settings.password_reset_confirm_rate_limit_window_seconds,
        clock=lambda: clock_box[0],
        error_message="Too many password reset confirmation attempts. Try again later.",
    )

    service = AuthService(
        uow_factory=lambda: _ApiFakeUoW(),  # type: ignore[arg-type,return-value]
        settings=settings,
        password_hasher=PasswordHasher(),
        auth_repo_factory=lambda _s: _MemoryAuthRepo(users, tokens, reset_tokens),
        customer_repo_factory=lambda _s: _MemoryCustomerRepo(profiles),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(outbox_jobs),
        clock=lambda: clock_box[0],
    )
    app.dependency_overrides[get_auth_service] = lambda: service
    app.dependency_overrides[get_password_reset_rate_limiter] = lambda: rate_limiter
    app.dependency_overrides[get_password_reset_confirm_rate_limiter] = lambda: confirm_rate_limiter
    app.dependency_overrides[get_login_rate_limiter] = lambda: login_rate_limiter
    app.dependency_overrides[get_register_rate_limiter] = lambda: register_rate_limiter
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
    return client, users, tokens, clock_box, outbox_jobs, rate_limiter


@pytest.mark.api
async def test_auth_register_and_login_http_contract() -> None:
    client, users, _tokens, _clock, _jobs, _rl = _create_test_client()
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
    client, _users, _tokens, _clock, _jobs, _rl = _create_test_client()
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
    client, _users, tokens, clock_box, _jobs, _rl = _create_test_client()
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


@pytest.mark.api
async def test_auth_password_reset_and_me_http_contract() -> None:
    client, _users, _tokens, _clock, outbox_jobs, rate_limiter = _create_test_client(
        rate_limit_requests=3
    )
    async with client:
        reg_resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "reset-api@example.ie",
                "password": "OldPassword123!",
                "first_name": "Siobhan",
                "last_name": "Burke",
                "phone": "+353871234567",
            },
        )
        assert reg_resp.status_code == 201
        user_id = reg_resp.json()["user"]["id"]
        access_token = reg_resp.json()["access_token"]
        refresh_token = reg_resp.json()["refresh_token"]

        me_resp = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert me_resp.status_code == 200
        assert me_resp.json()["email"] == "reset-api@example.ie"

        # Identical 202 response for unknown vs existing emails (no email enumeration)
        unknown_req = await client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "nobody@example.ie"},
        )
        known_req = await client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "RESET-API@example.ie"},
        )
        assert unknown_req.status_code == 202
        assert known_req.status_code == 202
        assert unknown_req.json() == known_req.json()
        assert len(outbox_jobs) == 1
        assert "reset_token" not in outbox_jobs[0].payload

        raw_reset_token = decrypt_outbox_secret(
            str(outbox_jobs[0].payload["encrypted_reset_token"]),
            key=Settings(app_env="test").outbox_encryption_key,
            associated_data=f"password_reset:{user_id}",
        )

        # Rate limiting kicks in after max_requests from same IP without partial consumption
        third_req = await client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "another@example.ie"},
        )
        assert third_req.status_code == 202
        fourth_req = await client.post(
            "/api/v1/auth/password-reset/request",
            json={"email": "fourth@example.ie"},
        )
        assert fourth_req.status_code == 429
        assert fourth_req.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert len(rate_limiter._buckets["pw_reset:email:fourth@example.ie"]) == 0

        # Confirm reset updates password and revokes active refresh token
        confirm_resp = await client.post(
            "/api/v1/auth/password-reset/confirm",
            json={"token": raw_reset_token, "new_password": "NewSecurePassword123!"},
        )
        assert confirm_resp.status_code == 200

        # Replaying single-use reset token fails
        replay_confirm = await client.post(
            "/api/v1/auth/password-reset/confirm",
            json={"token": raw_reset_token, "new_password": "AnotherPassword123!"},
        )
        assert replay_confirm.status_code == 401
        assert replay_confirm.json()["error"]["code"] == "INVALID_RESET_TOKEN"

        # Prior refresh token was revoked on password reset
        stale_refresh = await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": refresh_token},
        )
        assert stale_refresh.status_code == 401
        assert stale_refresh.json()["error"]["code"] == "REFRESH_TOKEN_REVOKED"

        # Old password rejected, new password succeeds
        old_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "reset-api@example.ie", "password": "OldPassword123!"},
        )
        assert old_login.status_code == 401
        new_login = await client.post(
            "/api/v1/auth/login",
            json={"email": "reset-api@example.ie", "password": "NewSecurePassword123!"},
        )
        assert new_login.status_code == 200


@pytest.mark.api
async def test_auth_login_rate_limiting_http_contract() -> None:
    client, _users, _tokens, _clock, _jobs, _rl = _create_test_client(login_rate_limit_requests=2)
    async with client:
        for idx in range(2):
            resp = await client.post(
                "/api/v1/auth/login",
                json={"email": f"attempt{idx}@example.ie", "password": "WrongPassword123!"},
            )
            assert resp.status_code == 401

        throttled = await client.post(
            "/api/v1/auth/login",
            json={"email": "attempt2@example.ie", "password": "WrongPassword123!"},
        )
        assert throttled.status_code == 429
        assert throttled.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert "login attempts" in throttled.json()["error"]["message"].lower()


@pytest.mark.api
async def test_auth_register_and_reset_confirm_enforce_rate_limits() -> None:
    client, _users, _tokens, _clock, _jobs, _rl = _create_test_client(
        register_rate_limit_requests=1,
        password_reset_confirm_rate_limit_requests=1,
    )
    async with client:
        first_reg = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "rl-reg-1@example.ie",
                "password": "SuperSecurePassword1!",
                "first_name": "Niamh",
                "last_name": "Doyle",
                "phone": "+353871234500",
            },
        )
        assert first_reg.status_code == 201

        second_reg = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "rl-reg-2@example.ie",
                "password": "SuperSecurePassword1!",
                "first_name": "Niamh",
                "last_name": "Doyle",
                "phone": "+353871234501",
            },
        )
        assert second_reg.status_code == 429
        assert second_reg.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert "registration attempts" in second_reg.json()["error"]["message"].lower()

        first_confirm = await client.post(
            "/api/v1/auth/password-reset/confirm",
            json={"token": "invalid-reset-token-1", "new_password": "NewSecurePassword123!"},
        )
        assert first_confirm.status_code == 401

        second_confirm = await client.post(
            "/api/v1/auth/password-reset/confirm",
            json={"token": "invalid-reset-token-2", "new_password": "NewSecurePassword123!"},
        )
        assert second_confirm.status_code == 429
        assert second_confirm.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"


@pytest.mark.unit
def test_extract_client_ip_only_trusts_forwarded_headers_from_configured_proxies() -> None:
    from app.modules.auth.dependencies import extract_client_ip
    from starlette.requests import Request

    untrusted_req = Request(
        {
            "type": "http",
            "client": ("198.51.100.10", 12345),
            "headers": [
                (b"x-forwarded-for", b"203.0.113.99"),
                (b"x-real-ip", b"203.0.113.88"),
            ],
        }
    )
    assert extract_client_ip(untrusted_req, trusted_proxy_ips="127.0.0.1,10.0.0.0/8") == (
        "198.51.100.10"
    )

    bff_req = Request(
        {
            "type": "http",
            "client": ("127.0.0.1", 12345),
            "headers": [(b"x-forwarded-for", b"203.0.113.77, 10.0.1.5")],
        }
    )
    assert extract_client_ip(bff_req, trusted_proxy_ips="127.0.0.1,10.0.0.0/8") == "203.0.113.77"


@pytest.mark.api
async def test_login_trust_boundary_blocks_spoofed_xff_and_isolates_trusted_proxy_clients() -> None:
    from app.modules.auth.dependencies import extract_client_ip

    _client, users, tokens, clock_box, outbox_jobs, _rl = _create_test_client(
        login_rate_limit_requests=2
    )
    settings = Settings(
        app_env="test",
        login_rate_limit_requests=2,
        trusted_proxy_ips="10.0.0.0/8,127.0.0.1",
    )
    app = create_app(settings)
    profiles: dict[UUID, CustomerProfileModel] = {}
    reset_tokens: list[PasswordResetTokenModel] = []
    login_rl = InMemorySlidingWindowRateLimiter(
        max_requests=2,
        window_seconds=900,
        clock=lambda: clock_box[0],
        error_message="Too many login attempts. Try again later.",
    )
    service = AuthService(
        uow_factory=lambda: _ApiFakeUoW(),  # type: ignore[arg-type,return-value]
        settings=settings,
        password_hasher=PasswordHasher(),
        auth_repo_factory=lambda _s: _MemoryAuthRepo(users, tokens, reset_tokens),
        customer_repo_factory=lambda _s: _MemoryCustomerRepo(profiles),
        outbox_repo_factory=lambda _s: _MemoryOutboxRepo(outbox_jobs),
        clock=lambda: clock_box[0],
    )
    app.dependency_overrides[get_auth_service] = lambda: service
    app.dependency_overrides[get_login_rate_limiter] = lambda: login_rl

    # 1. Direct untrusted peer cannot evade rate limiting by rotating X-Forwarded-For
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("198.51.100.10", 40000)),
        base_url="http://testserver",
    ) as direct_client:
        for idx, spoofed in enumerate(("203.0.113.1", "203.0.113.2")):
            resp = await direct_client.post(
                "/api/v1/auth/login",
                json={"email": f"direct-{idx}@example.ie", "password": "WrongPassword123!"},
                headers={"X-Forwarded-For": spoofed},
            )
            assert resp.status_code == 401
        blocked = await direct_client.post(
            "/api/v1/auth/login",
            json={"email": "direct-2@example.ie", "password": "WrongPassword123!"},
            headers={"X-Forwarded-For": "203.0.113.3"},
        )
        assert blocked.status_code == 429

    # 2. Trusted proxy peer isolates distinct forwarded clients behind same BFF IP
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 40001)),
        base_url="http://testserver",
    ) as bff_client:
        for idx in range(2):
            resp = await bff_client.post(
                "/api/v1/auth/login",
                json={"email": f"c1-{idx}@example.ie", "password": "WrongPassword123!"},
                headers={"X-Forwarded-For": "203.0.113.50, 10.0.1.8"},
            )
            assert resp.status_code == 401
        throttled_c1 = await bff_client.post(
            "/api/v1/auth/login",
            json={"email": "c1-2@example.ie", "password": "WrongPassword123!"},
            headers={"X-Forwarded-For": "203.0.113.50, 10.0.1.8"},
        )
        assert throttled_c1.status_code == 429

        # Distinct customer behind same trusted proxy is NOT locked out
        isolated_c2 = await bff_client.post(
            "/api/v1/auth/login",
            json={"email": "c2-0@example.ie", "password": "WrongPassword123!"},
            headers={"X-Forwarded-For": "203.0.113.51, 10.0.1.8"},
        )
        assert isolated_c2.status_code == 401
    _ = extract_client_ip
