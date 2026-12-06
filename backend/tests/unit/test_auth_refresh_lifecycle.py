from datetime import UTC, datetime, timedelta
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import AuthenticationError
from app.core.security import PasswordHasher, decode_access_token, hash_token_sha256
from app.modules.auth.models import PasswordResetTokenModel, RefreshTokenModel, UserModel
from app.modules.auth.schemas import LoginRequest, RefreshRequest, RegisterRequest
from app.modules.auth.service import AuthService
from app.modules.customers.models import CustomerAddressModel, CustomerProfileModel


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


class _InMemoryLifecycleStore:
    def __init__(self) -> None:
        self.users_by_email: dict[str, UserModel] = {}
        self.users_by_id: dict[UUID, UserModel] = {}
        self.refresh_tokens: list[RefreshTokenModel] = []
        self.profiles_by_user_id: dict[UUID, CustomerProfileModel] = {}


class _FakeAuthRepo:
    def __init__(self, store: _InMemoryLifecycleStore) -> None:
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
        return token

    async def get_password_reset_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> PasswordResetTokenModel | None:
        _ = (token_hash, for_update)
        return None


class _FakeCustomerRepo:
    def __init__(self, store: _InMemoryLifecycleStore) -> None:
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


def _build_service(
    store: _InMemoryLifecycleStore,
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
        clock=lambda: clock_box[0],
    )


@pytest.mark.unit
async def test_refresh_rotates_token_preserves_family_and_sets_replaced_by() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock_box = [t0]
    store = _InMemoryLifecycleStore()
    uow_log: list[_FakeUnitOfWork] = []
    service = _build_service(store, uow_log, clock_box)

    reg = await service.register(
        RegisterRequest(
            email="rotate@dublin.ie",
            password="StrongPassword123!",
            first_name="Maeve",
            last_name="Gallagher",
            phone="+353871234567",
        )
    )
    t1_record = store.refresh_tokens[0]

    t1 = t0 + timedelta(minutes=5)
    clock_box[0] = t1
    rotated = await service.refresh(RefreshRequest(refresh_token=reg.refresh_token))

    assert rotated.refresh_token != reg.refresh_token
    assert len(store.refresh_tokens) == 2
    t2_record = store.refresh_tokens[1]

    assert t1_record.revoked_at == t1
    assert t1_record.replaced_by_id == t2_record.id
    assert t2_record.family_id == t1_record.family_id
    assert t2_record.revoked_at is None
    assert t2_record.token_hash == hash_token_sha256(rotated.refresh_token)
    assert t2_record.expires_at == t1 + timedelta(days=30)

    decoded = decode_access_token(
        rotated.access_token,
        settings=Settings(app_env="test"),
        now=t1,
    )
    assert decoded.sub == str(t1_record.user_id)
    assert uow_log[-1].committed is True


@pytest.mark.unit
async def test_refresh_replay_of_rotated_token_revokes_entire_family_and_commits() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock_box = [t0]
    store = _InMemoryLifecycleStore()
    uow_log: list[_FakeUnitOfWork] = []
    service = _build_service(store, uow_log, clock_box)

    reg = await service.register(
        RegisterRequest(
            email="replay@dublin.ie",
            password="StrongPassword123!",
            first_name="Cian",
            last_name="Murphy",
            phone="+353871234567",
        )
    )
    clock_box[0] = t0 + timedelta(minutes=1)
    rot1 = await service.refresh(RefreshRequest(refresh_token=reg.refresh_token))
    clock_box[0] = t0 + timedelta(minutes=2)
    rot2 = await service.refresh(RefreshRequest(refresh_token=rot1.refresh_token))

    # Replay already-rotated initial token
    clock_box[0] = t0 + timedelta(minutes=3)
    with pytest.raises(AuthenticationError) as replay_exc:
        await service.refresh(RefreshRequest(refresh_token=reg.refresh_token))

    assert replay_exc.value.code == "REFRESH_TOKEN_REVOKED"
    # Critical: family revocation must be committed even though AuthenticationError is raised
    assert uow_log[-1].committed is True
    assert all(tok.revoked_at is not None for tok in store.refresh_tokens)

    # Even the latest un-used child token in the compromised family is now rejected
    with pytest.raises(AuthenticationError) as child_exc:
        await service.refresh(RefreshRequest(refresh_token=rot2.refresh_token))
    assert child_exc.value.code == "REFRESH_TOKEN_REVOKED"


@pytest.mark.unit
async def test_refresh_rejects_unknown_expired_and_inactive_user_tokens() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock_box = [t0]
    store = _InMemoryLifecycleStore()
    uow_log: list[_FakeUnitOfWork] = []
    service = _build_service(store, uow_log, clock_box)

    with pytest.raises(AuthenticationError) as unknown_exc:
        await service.refresh(RefreshRequest(refresh_token="non-existent-opaque-token"))
    assert unknown_exc.value.code == "INVALID_REFRESH_TOKEN"
    assert uow_log[-1].committed is False

    reg = await service.register(
        RegisterRequest(
            email="expired@dublin.ie",
            password="StrongPassword123!",
            first_name="Saoirse",
            last_name="Doyle",
            phone="+353871234567",
        )
    )

    # Advance past 30-day refresh TTL
    clock_box[0] = t0 + timedelta(days=30, seconds=1)
    with pytest.raises(AuthenticationError) as expired_exc:
        await service.refresh(RefreshRequest(refresh_token=reg.refresh_token))
    assert expired_exc.value.code == "REFRESH_TOKEN_EXPIRED"
    assert uow_log[-1].committed is False

    # Rewind within TTL, deactivate user, and confirm refresh is rejected + family revoked
    clock_box[0] = t0 + timedelta(minutes=10)
    store.users_by_email["expired@dublin.ie"].is_active = False
    with pytest.raises(AuthenticationError) as inactive_exc:
        await service.refresh(RefreshRequest(refresh_token=reg.refresh_token))
    assert inactive_exc.value.code == "INACTIVE_ACCOUNT"
    assert store.refresh_tokens[0].revoked_at is not None


@pytest.mark.unit
async def test_logout_revokes_target_family_or_all_user_sessions() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock_box = [t0]
    store = _InMemoryLifecycleStore()
    uow_log: list[_FakeUnitOfWork] = []
    service = _build_service(store, uow_log, clock_box)

    reg = await service.register(
        RegisterRequest(
            email="logout@dublin.ie",
            password="StrongPassword123!",
            first_name="Tadhg",
            last_name="Kelly",
            phone="+353871234567",
        )
    )
    second_login = await service.login(
        LoginRequest(email="logout@dublin.ie", password="StrongPassword123!")
    )
    user_id = reg.user.id

    # Logout targeting only first session family
    await service.logout(user_id=user_id, refresh_token=reg.refresh_token)
    assert store.refresh_tokens[0].revoked_at is not None
    assert store.refresh_tokens[1].revoked_at is None

    # Second session can still refresh
    rot_second = await service.refresh(RefreshRequest(refresh_token=second_login.refresh_token))
    assert rot_second.refresh_token != second_login.refresh_token

    # Logout without specifying a token revokes all remaining active tokens for the user
    await service.logout(user_id=user_id, refresh_token=None)
    assert all(tok.revoked_at is not None for tok in store.refresh_tokens)
    assert isinstance(uuid4(), UUID)


@pytest.mark.unit
async def test_logout_rejects_unknown_foreign_or_expired_tokens_while_staying_idempotent() -> None:
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    clock_box = [t0]
    store = _InMemoryLifecycleStore()
    uow_log: list[_FakeUnitOfWork] = []
    service = _build_service(store, uow_log, clock_box)

    owner = await service.register(
        RegisterRequest(
            email="owner-logout@dublin.ie",
            password="StrongPassword123!",
            first_name="Orla",
            last_name="Murphy",
            phone="+353871234567",
        )
    )
    other = await service.register(
        RegisterRequest(
            email="other-logout@dublin.ie",
            password="StrongPassword123!",
            first_name="Liam",
            last_name="Walsh",
            phone="+353871234568",
        )
    )

    # Unknown refresh token fails
    with pytest.raises(AuthenticationError) as unknown_exc:
        await service.logout(user_id=owner.user.id, refresh_token="does-not-exist")
    assert unknown_exc.value.code == "INVALID_REFRESH_TOKEN"
    assert uow_log[-1].committed is False

    # Another user's refresh token fails
    with pytest.raises(AuthenticationError) as foreign_exc:
        await service.logout(user_id=owner.user.id, refresh_token=other.refresh_token)
    assert foreign_exc.value.code == "INVALID_REFRESH_TOKEN"
    assert uow_log[-1].committed is False

    # First logout revokes owner's token; repeating logout with the already-revoked
    # (non-expired) token remains idempotent
    await service.logout(user_id=owner.user.id, refresh_token=owner.refresh_token)
    assert uow_log[-1].committed is True
    await service.logout(user_id=owner.user.id, refresh_token=owner.refresh_token)
    assert uow_log[-1].committed is True

    # Expired refresh token fails on logout
    clock_box[0] = t0 + timedelta(days=30, seconds=1)
    with pytest.raises(AuthenticationError) as expired_exc:
        await service.logout(user_id=other.user.id, refresh_token=other.refresh_token)
    assert expired_exc.value.code == "REFRESH_TOKEN_EXPIRED"
    assert uow_log[-1].committed is False
