from datetime import UTC, datetime, timedelta
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.exceptions import AuthenticationError, ConflictError
from app.core.security import (
    PasswordHasher,
    UserRole,
    decode_access_token,
    hash_token_sha256,
)
from app.modules.auth.models import PasswordResetTokenModel, RefreshTokenModel, UserModel
from app.modules.auth.schemas import LoginRequest, RegisterRequest
from app.modules.auth.service import AuthService
from app.modules.customers.models import (
    CustomerAddressModel,
    CustomerProfileModel,
    SubstitutionPreference,
)
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError


class FakeUnitOfWork:
    """In-memory UnitOfWork tracking commit/rollback lifecycle for unit tests."""

    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False
        self.rolled_back = False
        self.rollback_count = 0

    async def __aenter__(self) -> "FakeUnitOfWork":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if not self.committed and not self.rolled_back:
            self.rolled_back = True
            self.rollback_count += 1

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True
        self.rollback_count += 1


class InMemoryAuthStore:
    def __init__(self) -> None:
        self.users_by_email: dict[str, UserModel] = {}
        self.refresh_tokens: list[RefreshTokenModel] = []
        self.profiles_by_user_id: dict[UUID, CustomerProfileModel] = {}


class FakeAuthRepository:
    def __init__(self, store: InMemoryAuthStore) -> None:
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
        for user in self._store.users_by_email.values():
            if user.id == user_id:
                return user
        return None

    async def add_user(self, user: UserModel) -> UserModel:
        if user.email in self._store.users_by_email:
            raise ConflictError("Duplicate email", code="EMAIL_ALREADY_REGISTERED")
        self._store.users_by_email[user.email] = user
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


class FakeCustomerProfileRepository:
    def __init__(self, store: InMemoryAuthStore, *, fail_on_add: bool = False) -> None:
        self._store = store
        self._fail_on_add = fail_on_add

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        if self._fail_on_add:
            raise RuntimeError("Simulated profile persistence failure")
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
    store: InMemoryAuthStore,
    uow_log: list[FakeUnitOfWork],
    *,
    now: datetime,
    fail_profile_add: bool = False,
) -> AuthService:
    settings = Settings(app_env="test")

    def uow_factory() -> FakeUnitOfWork:
        uow = FakeUnitOfWork()
        uow_log.append(uow)
        return uow

    return AuthService(
        uow_factory=uow_factory,  # type: ignore[arg-type]
        settings=settings,
        password_hasher=PasswordHasher(),
        auth_repo_factory=lambda _session: FakeAuthRepository(store),
        customer_repo_factory=lambda _session: FakeCustomerProfileRepository(
            store, fail_on_add=fail_profile_add
        ),
        clock=lambda: now,
    )


@pytest.mark.unit
def test_register_request_normalizes_email_and_enforces_password_min_length() -> None:
    req = RegisterRequest(
        email="  Alice.Murphy@Example.IE ",
        password="StrongPassword123!",
        first_name=" Alice ",
        last_name=" Murphy ",
        phone=" +353871234567 ",
    )
    assert req.email == "alice.murphy@example.ie"
    assert req.first_name == "Alice"
    assert req.last_name == "Murphy"
    assert req.phone == "+353871234567"
    assert req.default_substitution_pref == SubstitutionPreference.ALLOW_SIMILAR

    with pytest.raises(ValidationError):
        RegisterRequest(
            email="alice@example.ie",
            password="short9ch",
            first_name="Alice",
            last_name="Murphy",
            phone="+353871234567",
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_phone", "expected_phone"),
    [
        ("087 123 4567", "+353871234567"),
        ("(085)-234-5678", "+353852345678"),
        ("01 234 5678", "+35312345678"),
        ("00353 87 123 4567", "+353871234567"),
        ("+353 86 987 6543", "+353869876543"),
        ("+44 7700 900077", "+447700900077"),
    ],
)
def test_register_and_profile_phone_validation_normalizes_irish_and_international(
    raw_phone: str, expected_phone: str
) -> None:
    from app.modules.customers.schemas import UpdateCustomerProfileRequest

    reg = RegisterRequest(
        email="alice@example.ie",
        password="StrongPassword123!",
        first_name="Alice",
        last_name="Murphy",
        phone=raw_phone,
    )
    upd = UpdateCustomerProfileRequest(phone=raw_phone)
    assert reg.phone == expected_phone
    assert upd.phone == expected_phone


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_phone",
    ["abcde", "123", "   123   ", "+353123", "+3530871234567", "+0123456789", "00012345"],
)
def test_register_and_profile_reject_invalid_phone_numbers(bad_phone: str) -> None:
    from app.modules.customers.schemas import UpdateCustomerProfileRequest

    with pytest.raises(ValidationError):
        RegisterRequest(
            email="alice@example.ie",
            password="StrongPassword123!",
            first_name="Alice",
            last_name="Murphy",
            phone=bad_phone,
        )
    with pytest.raises(ValidationError):
        UpdateCustomerProfileRequest(phone=bad_phone)


@pytest.mark.unit
async def test_register_creates_user_profile_hashed_password_and_tokens_atomically() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = InMemoryAuthStore()
    uow_log: list[FakeUnitOfWork] = []
    service = _build_service(store, uow_log, now=now)

    result = await service.register(
        RegisterRequest(
            email="Shopper@Dublin.ie",
            password="VerySecurePassword1!",
            first_name="Aoife",
            last_name="Byrne",
            phone="+353871112233",
            marketing_opt_in=True,
            default_substitution_pref=SubstitutionPreference.REFUND,
        )
    )

    assert len(uow_log) == 1
    assert uow_log[0].committed is True
    assert uow_log[0].rolled_back is False

    stored_user = store.users_by_email["shopper@dublin.ie"]
    assert stored_user.role == UserRole.CUSTOMER.value
    assert stored_user.is_active is True
    assert stored_user.password_hash.startswith("$argon2id$")
    assert stored_user.password_hash != "VerySecurePassword1!"

    stored_profile = store.profiles_by_user_id[stored_user.id]
    assert stored_profile.first_name == "Aoife"
    assert stored_profile.last_name == "Byrne"
    assert stored_profile.marketing_opt_in is True
    assert stored_profile.default_substitution_pref == SubstitutionPreference.REFUND.value

    assert len(store.refresh_tokens) == 1
    stored_token = store.refresh_tokens[0]
    assert stored_token.user_id == stored_user.id
    assert stored_token.token_hash == hash_token_sha256(result.refresh_token)
    assert stored_token.token_hash != result.refresh_token
    assert stored_token.expires_at == now + timedelta(days=30)

    decoded = decode_access_token(result.access_token, settings=Settings(app_env="test"), now=now)
    assert decoded.sub == str(stored_user.id)
    assert decoded.role == UserRole.CUSTOMER
    assert decoded.exp == now + timedelta(minutes=15)
    assert result.expires_in == 900
    assert result.token_type == "bearer"
    assert result.user.email == "shopper@dublin.ie"


@pytest.mark.unit
async def test_register_rolls_back_when_profile_persistence_fails() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = InMemoryAuthStore()
    uow_log: list[FakeUnitOfWork] = []
    service = _build_service(store, uow_log, now=now, fail_profile_add=True)

    with pytest.raises(RuntimeError, match="Simulated profile persistence failure"):
        await service.register(
            RegisterRequest(
                email="broken@dublin.ie",
                password="VerySecurePassword1!",
                first_name="Liam",
                last_name="O'Connor",
                phone="+353871112234",
            )
        )

    assert len(uow_log) == 1
    assert uow_log[0].committed is False
    assert uow_log[0].rolled_back is True


@pytest.mark.unit
async def test_register_rejects_duplicate_email_with_conflict_error() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = InMemoryAuthStore()
    uow_log: list[FakeUnitOfWork] = []
    service = _build_service(store, uow_log, now=now)

    req = RegisterRequest(
        email="dup@dublin.ie",
        password="VerySecurePassword1!",
        first_name="Ciara",
        last_name="Kelly",
        phone="+353871112235",
    )
    await service.register(req)

    with pytest.raises(ConflictError) as exc_info:
        await service.register(req)

    assert exc_info.value.code == "EMAIL_ALREADY_REGISTERED"
    assert uow_log[1].committed is False
    assert uow_log[1].rolled_back is True


@pytest.mark.unit
async def test_login_authenticates_active_user_and_rejects_bad_password_or_inactive_user() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = InMemoryAuthStore()
    uow_log: list[FakeUnitOfWork] = []
    service = _build_service(store, uow_log, now=now)

    await service.register(
        RegisterRequest(
            email="user@dublin.ie",
            password="VerySecurePassword1!",
            first_name="Niamh",
            last_name="Doyle",
            phone="+353871112236",
        )
    )

    login_res = await service.login(
        LoginRequest(email="USER@dublin.ie", password="VerySecurePassword1!")
    )
    assert login_res.user.email == "user@dublin.ie"
    assert len(store.refresh_tokens) == 2

    with pytest.raises(AuthenticationError) as bad_pw_exc:
        await service.login(LoginRequest(email="user@dublin.ie", password="WrongPassword123!"))
    assert bad_pw_exc.value.code == "INVALID_CREDENTIALS"

    with pytest.raises(AuthenticationError) as unknown_exc:
        await service.login(LoginRequest(email="nobody@dublin.ie", password="VerySecurePassword1!"))
    assert unknown_exc.value.code == "INVALID_CREDENTIALS"

    store.users_by_email["user@dublin.ie"].is_active = False
    with pytest.raises(AuthenticationError) as inactive_exc:
        await service.login(LoginRequest(email="user@dublin.ie", password="VerySecurePassword1!"))
    assert inactive_exc.value.code == "INACTIVE_ACCOUNT"
    assert isinstance(uuid4(), UUID)


@pytest.mark.unit
async def test_register_explicitly_rolls_back_once_on_integrity_error_race() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = InMemoryAuthStore()
    uow_log: list[FakeUnitOfWork] = []

    class _RacingAuthRepo(FakeAuthRepository):
        async def add_user(self, user: UserModel) -> UserModel:
            raise IntegrityError("INSERT INTO users ...", {}, Exception("uq_users_email"))

    def uow_factory() -> FakeUnitOfWork:
        uow = FakeUnitOfWork()
        uow_log.append(uow)
        return uow

    service = AuthService(
        uow_factory=uow_factory,  # type: ignore[arg-type]
        settings=Settings(app_env="test"),
        password_hasher=PasswordHasher(),
        auth_repo_factory=lambda _session: _RacingAuthRepo(store),
        customer_repo_factory=lambda _session: FakeCustomerProfileRepository(store),
        clock=lambda: now,
    )

    with pytest.raises(ConflictError) as exc_info:
        await service.register(
            RegisterRequest(
                email="race@dublin.ie",
                password="VerySecurePassword1!",
                first_name="Orla",
                last_name="Ryan",
                phone="+353871112239",
            )
        )

    assert exc_info.value.code == "EMAIL_ALREADY_REGISTERED"
    assert len(uow_log) == 1
    assert uow_log[0].committed is False
    assert uow_log[0].rolled_back is True
    assert uow_log[0].rollback_count == 1


@pytest.mark.unit
async def test_auth_service_caches_dummy_hash_across_instances_while_verifying_unknown_users() -> (
    None
):
    class _SpyHasher(PasswordHasher):
        def __init__(self) -> None:
            super().__init__()
            self.hash_calls = 0
            self.verify_calls = 0

        def hash_password(self, plain_password: str) -> str:
            self.hash_calls += 1
            return super().hash_password(plain_password)

        def verify_password(self, plain_password: str, password_hash: str) -> bool:
            self.verify_calls += 1
            return super().verify_password(plain_password, password_hash)

    store = InMemoryAuthStore()
    spy_hasher = _SpyHasher()
    settings = Settings(app_env="test")

    for _ in range(5):
        AuthService(
            uow_factory=FakeUnitOfWork,  # type: ignore[arg-type]
            settings=settings,
            password_hasher=spy_hasher,
            auth_repo_factory=lambda _s: FakeAuthRepository(store),
            customer_repo_factory=lambda _s: FakeCustomerProfileRepository(store),
        )

    assert spy_hasher.hash_calls == 0

    service = AuthService(
        uow_factory=FakeUnitOfWork,  # type: ignore[arg-type]
        settings=settings,
        password_hasher=spy_hasher,
        auth_repo_factory=lambda _s: FakeAuthRepository(store),
        customer_repo_factory=lambda _s: FakeCustomerProfileRepository(store),
    )
    with pytest.raises(AuthenticationError) as exc_info:
        await service.login(LoginRequest(email="missing@dublin.ie", password="SomePassword123!"))

    assert exc_info.value.code == "INVALID_CREDENTIALS"
    assert spy_hasher.hash_calls == 0
    assert spy_hasher.verify_calls == 1
