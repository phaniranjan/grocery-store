from datetime import UTC, datetime, timedelta
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import (
    AuthenticationError,
    PermissionDeniedError,
    RateLimitExceededError,
)
from app.core.security import PasswordHasher, UserRole, decrypt_outbox_secret, hash_token_sha256
from app.modules.auth.dependencies import (
    require_admin,
    require_picker_staff,
    require_store_manager,
)
from app.modules.auth.models import PasswordResetTokenModel, RefreshTokenModel, UserModel
from app.modules.auth.rate_limiter import InMemorySlidingWindowRateLimiter
from app.modules.auth.schemas import (
    AuthenticatedUserResponse,
    LoginRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
    RefreshRequest,
    RegisterRequest,
)
from app.modules.auth.service import AuthService
from app.modules.customers.models import CustomerAddressModel, CustomerProfileModel
from app.modules.notifications.models import OutboxJobModel


class _FakeUnitOfWork:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self) -> "_FakeUnitOfWork":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if not self.committed and not self.rolled_back:
            self.rolled_back = True

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class _InMemoryResetStore:
    def __init__(self) -> None:
        self.users_by_email: dict[str, UserModel] = {}
        self.users_by_id: dict[UUID, UserModel] = {}
        self.refresh_tokens: list[RefreshTokenModel] = []
        self.reset_tokens: list[PasswordResetTokenModel] = []
        self.outbox_jobs: list[OutboxJobModel] = []
        self.profiles_by_user_id: dict[UUID, CustomerProfileModel] = {}


class _FakeAuthRepo:
    def __init__(self, store: _InMemoryResetStore) -> None:
        self._store = store

    async def get_user_by_email(self, email: str) -> UserModel | None:
        return self._store.users_by_email.get(email)

    async def get_user_by_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> UserModel | None:
        _ = for_update
        return self._store.users_by_id.get(user_id)

    async def add_user(self, user: UserModel) -> UserModel:
        self._store.users_by_email[user.email] = user
        self._store.users_by_id[user.id] = user
        return user

    async def add_refresh_token(self, token: RefreshTokenModel) -> RefreshTokenModel:
        self._store.refresh_tokens.append(token)
        return token

    async def get_refresh_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> RefreshTokenModel | None:
        _ = for_update
        for token in self._store.refresh_tokens:
            if token.token_hash == token_hash:
                return token
        return None

    async def revoke_refresh_token_family(
        self,
        family_id: UUID,
        *,
        revoked_at: datetime,
    ) -> None:
        for token in self._store.refresh_tokens:
            if token.family_id == family_id and token.revoked_at is None:
                token.revoked_at = revoked_at

    async def revoke_all_user_refresh_tokens(
        self,
        user_id: UUID,
        *,
        revoked_at: datetime,
    ) -> None:
        for token in self._store.refresh_tokens:
            if token.user_id == user_id and token.revoked_at is None:
                token.revoked_at = revoked_at

    async def add_password_reset_token(
        self,
        token: PasswordResetTokenModel,
    ) -> PasswordResetTokenModel:
        self._store.reset_tokens.append(token)
        return token

    async def get_password_reset_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> PasswordResetTokenModel | None:
        _ = for_update
        for token in self._store.reset_tokens:
            if token.token_hash == token_hash:
                return token
        return None


class _FakeCustomerRepo:
    def __init__(self, store: _InMemoryResetStore) -> None:
        self._store = store

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        self._store.profiles_by_user_id[profile.user_id] = profile
        return profile

    async def get_by_user_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> CustomerProfileModel | None:
        _ = for_update
        return self._store.profiles_by_user_id.get(user_id)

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


class _FakeOutboxRepo:
    def __init__(self, store: _InMemoryResetStore) -> None:
        self._store = store

    async def add_job(self, job: OutboxJobModel) -> OutboxJobModel:
        self._store.outbox_jobs.append(job)
        return job


def _build_service(
    store: _InMemoryResetStore,
    uow_log: list[_FakeUnitOfWork],
    clock_box: list[datetime],
) -> AuthService:
    settings = Settings(app_env="test")

    def uow_factory() -> _FakeUnitOfWork:
        uow = _FakeUnitOfWork()
        uow_log.append(uow)
        return uow

    return AuthService(
        uow_factory=uow_factory,  # type: ignore[arg-type]
        settings=settings,
        password_hasher=PasswordHasher(),
        auth_repo_factory=lambda _s: _FakeAuthRepo(store),
        customer_repo_factory=lambda _s: _FakeCustomerRepo(store),
        outbox_repo_factory=lambda _s: _FakeOutboxRepo(store),
        clock=lambda: clock_box[0],
    )


@pytest.mark.unit
async def test_password_reset_request_issues_30min_hashed_token_and_avoids_enumeration() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock_box = [t0]
    store = _InMemoryResetStore()
    uow_log: list[_FakeUnitOfWork] = []
    service = _build_service(store, uow_log, clock_box)

    reg = await service.register(
        RegisterRequest(
            email="ResetUser@Dublin.ie",
            password="OldPassword123!",
            first_name="Niamh",
            last_name="Ryan",
            phone="+353871234567",
        )
    )

    known_res = await service.request_password_reset(
        PasswordResetRequest(email="RESETUSER@dublin.ie")
    )
    unknown_res = await service.request_password_reset(
        PasswordResetRequest(email="missing@dublin.ie")
    )

    assert known_res.message == unknown_res.message
    assert len(store.reset_tokens) == 1
    assert len(store.outbox_jobs) == 1

    reset_record = store.reset_tokens[0]
    outbox_job = store.outbox_jobs[0]
    assert "reset_token" not in outbox_job.payload
    encrypted_token = str(outbox_job.payload["encrypted_reset_token"])
    raw_reset_token = decrypt_outbox_secret(
        encrypted_token,
        key=Settings(app_env="test").outbox_encryption_key,
        associated_data=f"password_reset:{reg.user.id}",
    )

    assert reset_record.user_id == reg.user.id
    assert reset_record.token_hash == hash_token_sha256(raw_reset_token)
    assert reset_record.token_hash != raw_reset_token
    assert encrypted_token != raw_reset_token
    assert reset_record.expires_at == t0 + timedelta(minutes=30)
    assert reset_record.used_at is None
    assert outbox_job.job_type == "EMAIL_PASSWORD_RESET"


@pytest.mark.unit
async def test_password_reset_confirm_updates_password_and_revokes_sessions() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock_box = [t0]
    store = _InMemoryResetStore()
    uow_log: list[_FakeUnitOfWork] = []
    service = _build_service(store, uow_log, clock_box)

    reg = await service.register(
        RegisterRequest(
            email="confirm@dublin.ie",
            password="OldPassword123!",
            first_name="Liam",
            last_name="Byrne",
            phone="+353871234567",
        )
    )
    login2 = await service.login(
        LoginRequest(email="confirm@dublin.ie", password="OldPassword123!")
    )
    await service.request_password_reset(PasswordResetRequest(email="confirm@dublin.ie"))
    raw_token = decrypt_outbox_secret(
        str(store.outbox_jobs[0].payload["encrypted_reset_token"]),
        key=Settings(app_env="test").outbox_encryption_key,
        associated_data=f"password_reset:{reg.user.id}",
    )

    clock_box[0] = t0 + timedelta(minutes=10)
    await service.confirm_password_reset(
        PasswordResetConfirmRequest(
            token=raw_token,
            new_password="BrandNewPassword99!",
        )
    )

    assert store.reset_tokens[0].used_at == clock_box[0]
    # All active refresh tokens from both sessions must be revoked
    assert all(tok.revoked_at == clock_box[0] for tok in store.refresh_tokens)

    with pytest.raises(AuthenticationError) as old_refresh_exc:
        await service.refresh(RefreshRequest(refresh_token=reg.refresh_token))
    assert old_refresh_exc.value.code == "REFRESH_TOKEN_REVOKED"

    with pytest.raises(AuthenticationError) as second_refresh_exc:
        await service.refresh(RefreshRequest(refresh_token=login2.refresh_token))
    assert second_refresh_exc.value.code == "REFRESH_TOKEN_REVOKED"

    # Single-use: replaying the reset token fails
    with pytest.raises(AuthenticationError) as reuse_exc:
        await service.confirm_password_reset(
            PasswordResetConfirmRequest(
                token=raw_token,
                new_password="AnotherPassword88!",
            )
        )
    assert reuse_exc.value.code == "INVALID_RESET_TOKEN"

    # Old password rejected, new password works
    with pytest.raises(AuthenticationError):
        await service.login(LoginRequest(email="confirm@dublin.ie", password="OldPassword123!"))
    new_login = await service.login(
        LoginRequest(email="confirm@dublin.ie", password="BrandNewPassword99!")
    )
    assert new_login.user.email == "confirm@dublin.ie"


@pytest.mark.unit
async def test_password_reset_confirm_rejects_expired_token() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock_box = [t0]
    store = _InMemoryResetStore()
    uow_log: list[_FakeUnitOfWork] = []
    service = _build_service(store, uow_log, clock_box)

    reg = await service.register(
        RegisterRequest(
            email="exp-reset@dublin.ie",
            password="OldPassword123!",
            first_name="Aoife",
            last_name="Nolan",
            phone="+353871234567",
        )
    )
    await service.request_password_reset(PasswordResetRequest(email="exp-reset@dublin.ie"))
    raw_token = decrypt_outbox_secret(
        str(store.outbox_jobs[0].payload["encrypted_reset_token"]),
        key=Settings(app_env="test").outbox_encryption_key,
        associated_data=f"password_reset:{reg.user.id}",
    )

    clock_box[0] = t0 + timedelta(minutes=30, seconds=1)
    with pytest.raises(AuthenticationError) as exc_info:
        await service.confirm_password_reset(
            PasswordResetConfirmRequest(token=raw_token, new_password="NewPassword123!")
        )
    assert exc_info.value.code == "INVALID_RESET_TOKEN"
    assert uow_log[-1].committed is False


@pytest.mark.unit
async def test_password_reset_rate_limiter_enforces_window_limits_atomically() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    limiter = InMemorySlidingWindowRateLimiter(
        max_requests=2,
        window_seconds=60,
        clock=lambda: now,
    )
    await limiter.check_and_consume(["pw_reset:ip:10.0.0.1", "pw_reset:email:target@dublin.ie"])
    await limiter.check_and_consume(["pw_reset:ip:10.0.0.2", "pw_reset:email:target@dublin.ie"])

    # Email quota is now exhausted; a third request from a fresh IP must fail WITHOUT
    # consuming quota for that fresh IP.
    with pytest.raises(RateLimitExceededError) as exc_info:
        await limiter.check_and_consume(["pw_reset:ip:10.0.0.3", "pw_reset:email:target@dublin.ie"])
    assert exc_info.value.code == "RATE_LIMIT_EXCEEDED"
    assert len(limiter._buckets["pw_reset:ip:10.0.0.3"]) == 0

    # Confirm fresh IP can still make its full quota for a different email
    await limiter.check_and_consume(["pw_reset:ip:10.0.0.3", "pw_reset:email:other@dublin.ie"])
    assert len(limiter._buckets["pw_reset:ip:10.0.0.3"]) == 1


@pytest.mark.unit
def test_rbac_role_guards_enforce_picker_manager_and_admin_boundaries() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    users = {
        role: AuthenticatedUserResponse(
            id=uuid4(),
            email=f"{role.value.lower()}@dublin.ie",
            role=role,
            is_active=True,
            email_verified_at=None,
            created_at=now,
        )
        for role in UserRole
    }

    picker_guard = require_picker_staff
    manager_guard = require_store_manager
    admin_guard = require_admin

    # CUSTOMER cannot access any staff/admin operation
    for guard in (picker_guard, manager_guard, admin_guard):
        with pytest.raises(PermissionDeniedError):
            guard(users[UserRole.CUSTOMER])

    # PICKER_STAFF can access picker operations, but is denied manager and admin operations
    assert picker_guard(users[UserRole.PICKER_STAFF]).role == UserRole.PICKER_STAFF
    for guard in (manager_guard, admin_guard):
        with pytest.raises(PermissionDeniedError):
            guard(users[UserRole.PICKER_STAFF])

    # STORE_MANAGER can access picker + manager operations, but is denied admin-only operations
    assert picker_guard(users[UserRole.STORE_MANAGER]).role == UserRole.STORE_MANAGER
    assert manager_guard(users[UserRole.STORE_MANAGER]).role == UserRole.STORE_MANAGER
    with pytest.raises(PermissionDeniedError):
        admin_guard(users[UserRole.STORE_MANAGER])

    # ADMIN has full access
    for guard in (picker_guard, manager_guard, admin_guard):
        assert guard(users[UserRole.ADMIN]).role == UserRole.ADMIN
