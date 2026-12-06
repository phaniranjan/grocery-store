from datetime import UTC, datetime
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.core.exceptions import ConflictError, NotFoundError
from app.core.security import UserRole
from app.modules.audit.models import AuditLogModel
from app.modules.auth.models import PasswordResetTokenModel, RefreshTokenModel, UserModel
from app.modules.customers.eircode import normalize_and_validate_eircode
from app.modules.customers.models import (
    CustomerAddressModel,
    CustomerProfileModel,
    SubstitutionPreference,
)
from app.modules.customers.schemas import (
    CreateCustomerAddressRequest,
    UpdateCustomerAddressRequest,
    UpdateCustomerProfileRequest,
)
from app.modules.customers.service import CustomerService
from pydantic import ValidationError


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self) -> "_FakeUoW":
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


class _InMemoryCustomerStore:
    def __init__(self) -> None:
        self.users: dict[UUID, UserModel] = {}
        self.profiles_by_user: dict[UUID, CustomerProfileModel] = {}
        self.addresses: dict[UUID, CustomerAddressModel] = {}
        self.refresh_tokens: list[RefreshTokenModel] = []
        self.audit_logs: list[AuditLogModel] = []
        self.active_orders_customer_ids: set[UUID] = set()
        self.deleted_device_user_ids: list[UUID] = []
        self.masked_delivery_calls: list[tuple[UUID, datetime]] = []


class _FakeAuthRepo:
    def __init__(self, store: _InMemoryCustomerStore) -> None:
        self._store = store

    async def get_user_by_email(self, email: str) -> UserModel | None:
        for user in self._store.users.values():
            if user.email == email:
                return user
        return None

    async def get_user_by_id(self, user_id: UUID, *, for_update: bool = False) -> UserModel | None:
        _ = for_update
        return self._store.users.get(user_id)

    async def add_user(self, user: UserModel) -> UserModel:
        self._store.users[user.id] = user
        return user

    async def add_refresh_token(self, token: RefreshTokenModel) -> RefreshTokenModel:
        self._store.refresh_tokens.append(token)
        return token

    async def get_refresh_token_by_hash(
        self, token_hash: str, *, for_update: bool = False
    ) -> RefreshTokenModel | None:
        _ = (token_hash, for_update)
        return None

    async def revoke_refresh_token_family(self, family_id: UUID, *, revoked_at: datetime) -> None:
        _ = (family_id, revoked_at)

    async def revoke_all_user_refresh_tokens(self, user_id: UUID, *, revoked_at: datetime) -> None:
        for token in self._store.refresh_tokens:
            if token.user_id == user_id and token.revoked_at is None:
                token.revoked_at = revoked_at

    async def add_password_reset_token(
        self, token: PasswordResetTokenModel
    ) -> PasswordResetTokenModel:
        return token

    async def get_password_reset_token_by_hash(
        self, token_hash: str, *, for_update: bool = False
    ) -> PasswordResetTokenModel | None:
        _ = (token_hash, for_update)
        return None


class _FakeCustomerRepo:
    def __init__(self, store: _InMemoryCustomerStore) -> None:
        self._store = store

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        self._store.profiles_by_user[profile.user_id] = profile
        return profile

    async def get_by_user_id(
        self, user_id: UUID, *, for_update: bool = False
    ) -> CustomerProfileModel | None:
        _ = for_update
        return self._store.profiles_by_user.get(user_id)

    async def list_addresses(self, customer_id: UUID) -> list[CustomerAddressModel]:
        matching = [a for a in self._store.addresses.values() if a.customer_id == customer_id]
        return sorted(matching, key=lambda a: (not a.is_default, a.created_at))

    async def get_address_by_id(
        self,
        address_id: UUID,
        *,
        customer_id: UUID,
        for_update: bool = False,
    ) -> CustomerAddressModel | None:
        _ = for_update
        addr = self._store.addresses.get(address_id)
        if addr is None or addr.customer_id != customer_id:
            return None
        return addr

    async def add_address(self, address: CustomerAddressModel) -> CustomerAddressModel:
        self._store.addresses[address.id] = address
        return address

    async def delete_address(self, address: CustomerAddressModel) -> None:
        self._store.addresses.pop(address.id, None)

    async def clear_default_address(self, customer_id: UUID) -> None:
        for addr in self._store.addresses.values():
            if addr.customer_id == customer_id and addr.is_default:
                addr.is_default = False

    async def delete_all_addresses(self, customer_id: UUID) -> int:
        to_delete = [
            aid for aid, a in self._store.addresses.items() if a.customer_id == customer_id
        ]
        for aid in to_delete:
            del self._store.addresses[aid]
        return len(to_delete)

    async def has_active_orders(self, customer_id: UUID) -> bool:
        return customer_id in self._store.active_orders_customer_ids

    async def delete_user_device_tokens(self, user_id: UUID) -> None:
        self._store.deleted_device_user_ids.append(user_id)

    async def mask_delivery_fulfilments_pii(self, customer_id: UUID, *, masked_at: datetime) -> int:
        self._store.masked_delivery_calls.append((customer_id, masked_at))
        return 2


class _FakeAuditRepo:
    def __init__(self, store: _InMemoryCustomerStore) -> None:
        self._store = store

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._store.audit_logs.append(entry)
        return entry


def _seed_customer(
    store: _InMemoryCustomerStore,
    *,
    now: datetime,
) -> tuple[UserModel, CustomerProfileModel]:
    uid = uuid4()
    user = UserModel(
        id=uid,
        email="aoife@dublin.ie",
        password_hash="hashed",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    profile = CustomerProfileModel(
        id=uuid4(),
        user_id=uid,
        first_name="Aoife",
        last_name="Murphy",
        phone="+353871234567",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
        created_at=now,
        updated_at=now,
    )
    store.users[uid] = user
    store.profiles_by_user[uid] = profile
    return user, profile


def _build_service(
    store: _InMemoryCustomerStore,
    uow_log: list[_FakeUoW],
    now: datetime,
) -> CustomerService:
    def uow_factory() -> _FakeUoW:
        uow = _FakeUoW()
        uow_log.append(uow)
        return uow

    return CustomerService(
        uow_factory=uow_factory,  # type: ignore[arg-type]
        customer_repo_factory=lambda _s: _FakeCustomerRepo(store),
        auth_repo_factory=lambda _s: _FakeAuthRepo(store),
        audit_repo_factory=lambda _s: _FakeAuditRepo(store),
        clock=lambda: now,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw_eircode", "expected"),
    [
        ("d02x285", "D02 X285"),
        ("  D02  x285 ", "D02 X285"),
        ("d6w xy12", "D6W XY12"),
        ("A65 F4E2", "A65 F4E2"),
    ],
)
def test_eircode_normalization_and_validation_accepts_valid_codes(
    raw_eircode: str, expected: str
) -> None:
    assert normalize_and_validate_eircode(raw_eircode) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_eircode",
    [
        "",
        "D02",
        "D02 X28",
        "D02 X2859",
        "B02 X285",  # 'B' invalid in Eircode routing key
        "202 X285",  # numeric first character invalid in routing key
        "DAB X285",  # letters in positions 2-3 invalid in routing key
        "D0A X285",  # letter in position 3 invalid outside D6W
        "A6W X285",  # 'W' in position 3 only valid for D6W
        "D5W X285",  # 'W' in position 3 only valid for D6W
        "D02 Z285",  # 'Z' invalid in Eircode unique identifier
        "SW1A 1AA",
    ],
)
def test_eircode_validation_rejects_invalid_codes(bad_eircode: str) -> None:
    with pytest.raises(ValueError):
        normalize_and_validate_eircode(bad_eircode)


@pytest.mark.unit
async def test_customer_profile_and_address_lifecycle_and_ownership() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = _InMemoryCustomerStore()
    uow_log: list[_FakeUoW] = []
    user, _profile = _seed_customer(store, now=now)
    other_user, _other_profile = _seed_customer(store, now=now)
    service = _build_service(store, uow_log, now)

    fetched = await service.get_my_profile(user.id)
    assert fetched.email == "aoife@dublin.ie"
    assert fetched.first_name == "Aoife"

    updated = await service.update_my_profile(
        user.id,
        UpdateCustomerProfileRequest(
            first_name="Aoife-Mae",
            default_substitution_pref=SubstitutionPreference.REFUND,
            marketing_opt_in=True,
        ),
    )
    assert updated.first_name == "Aoife-Mae"
    assert updated.default_substitution_pref == SubstitutionPreference.REFUND
    assert updated.marketing_opt_in is True

    addr1 = await service.create_address(
        user.id,
        CreateCustomerAddressRequest(
            label="Home",
            line_1="14 Grafton Street",
            city="Dublin",
            county="Dublin",
            eircode="d02x285",
            is_default=True,
        ),
    )
    assert addr1.eircode == "D02 X285"
    assert addr1.is_default is True

    addr2 = await service.create_address(
        user.id,
        CreateCustomerAddressRequest(
            label="Work",
            line_1="20 Merrion Square",
            city="Dublin",
            county="Dublin",
            eircode="D02 R296",
            is_default=True,
        ),
    )
    assert addr2.is_default is True
    listed = await service.list_addresses(user.id)
    assert [a.id for a in listed] == [addr2.id, addr1.id]
    assert listed[1].is_default is False

    # Other customer cannot patch or delete addr1
    with pytest.raises(NotFoundError):
        await service.update_address(
            other_user.id,
            addr1.id,
            UpdateCustomerAddressRequest(label="Hijacked"),
        )
    with pytest.raises(NotFoundError):
        await service.delete_address(other_user.id, addr1.id)

    with pytest.raises(ValidationError):
        UpdateCustomerProfileRequest()
    with pytest.raises(ValidationError):
        UpdateCustomerAddressRequest()


@pytest.mark.unit
async def test_gdpr_anonymization_blocks_active_orders_and_scrubs_pii_with_audit() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    store = _InMemoryCustomerStore()
    uow_log: list[_FakeUoW] = []
    user, profile = _seed_customer(store, now=now)
    service = _build_service(store, uow_log, now)

    store.refresh_tokens.append(
        RefreshTokenModel(
            id=uuid4(),
            user_id=user.id,
            token_hash="a" * 64,
            family_id=uuid4(),
            expires_at=now,
        )
    )
    await service.create_address(
        user.id,
        CreateCustomerAddressRequest(
            label="Home",
            line_1="14 Grafton Street",
            city="Dublin",
            county="Dublin",
            eircode="D02 X285",
            is_default=True,
        ),
    )

    # Blocked when active non-terminal order exists
    store.active_orders_customer_ids.add(profile.id)
    with pytest.raises(ConflictError) as conflict_exc:
        await service.delete_my_account(
            user_id=user.id,
            ip_address="192.0.2.10",
            request_id="req-gdpr-1",
        )
    assert conflict_exc.value.code == "ACTIVE_ORDERS_EXIST"
    assert user.is_active is True

    # Allowed once no active orders remain
    store.active_orders_customer_ids.clear()
    await service.delete_my_account(
        user_id=user.id,
        ip_address="192.0.2.10",
        request_id="req-gdpr-2",
    )

    assert user.email == f"deleted_{user.id}@anonymized.local"
    assert user.is_active is False
    assert profile.first_name == "[REDACTED]"
    assert profile.last_name == "[REDACTED]"
    assert profile.phone == "[REDACTED]"
    assert profile.marketing_opt_in is False
    assert profile.anonymized_at == now
    assert store.addresses == {}
    assert store.refresh_tokens[0].revoked_at == now
    assert store.deleted_device_user_ids == [user.id]
    assert store.masked_delivery_calls == [(profile.id, now)]
    assert len(store.audit_logs) == 1
    assert store.audit_logs[0].action == "CUSTOMER_GDPR_ANONYMIZED"
    assert store.audit_logs[0].entity_id == profile.id
    assert store.audit_logs[0].request_id == "req-gdpr-2"
    assert store.audit_logs[0].after_state is not None
    assert store.audit_logs[0].after_state["masked_delivery_fulfilments_count"] == 2
