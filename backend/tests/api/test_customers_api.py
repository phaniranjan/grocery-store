from datetime import UTC, datetime
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.config import Settings
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.audit.models import AuditLogModel
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import PasswordResetTokenModel, RefreshTokenModel, UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.customers.dependencies import get_customer_service
from app.modules.customers.models import (
    CustomerAddressModel,
    CustomerProfileModel,
    SubstitutionPreference,
)
from app.modules.customers.service import CustomerService
from httpx import ASGITransport, AsyncClient


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()
        self.committed = False

    async def __aenter__(self) -> "_FakeUoW":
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


class _MemoryState:
    def __init__(self) -> None:
        self.users: dict[UUID, UserModel] = {}
        self.profiles: dict[UUID, CustomerProfileModel] = {}
        self.addresses: dict[UUID, CustomerAddressModel] = {}
        self.refresh_tokens: list[RefreshTokenModel] = []
        self.audit_logs: list[AuditLogModel] = []
        self.active_orders_customer_ids: set[UUID] = set()


class _FakeAuthRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_user_by_email(self, email: str) -> UserModel | None:
        for u in self._state.users.values():
            if u.email == email:
                return u
        return None

    async def get_user_by_id(self, user_id: UUID, *, for_update: bool = False) -> UserModel | None:
        _ = for_update
        return self._state.users.get(user_id)

    async def add_user(self, user: UserModel) -> UserModel:
        self._state.users[user.id] = user
        return user

    async def add_refresh_token(self, token: RefreshTokenModel) -> RefreshTokenModel:
        self._state.refresh_tokens.append(token)
        return token

    async def get_refresh_token_by_hash(
        self, token_hash: str, *, for_update: bool = False
    ) -> RefreshTokenModel | None:
        _ = (token_hash, for_update)
        return None

    async def revoke_refresh_token_family(self, family_id: UUID, *, revoked_at: datetime) -> None:
        _ = (family_id, revoked_at)

    async def revoke_all_user_refresh_tokens(self, user_id: UUID, *, revoked_at: datetime) -> None:
        for token in self._state.refresh_tokens:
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
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        self._state.profiles[profile.user_id] = profile
        return profile

    async def get_by_user_id(
        self, user_id: UUID, *, for_update: bool = False
    ) -> CustomerProfileModel | None:
        _ = for_update
        return self._state.profiles.get(user_id)

    async def list_addresses(self, customer_id: UUID) -> list[CustomerAddressModel]:
        matching = [a for a in self._state.addresses.values() if a.customer_id == customer_id]
        return sorted(matching, key=lambda a: (not a.is_default, a.created_at))

    async def get_address_by_id(
        self,
        address_id: UUID,
        *,
        customer_id: UUID,
        for_update: bool = False,
    ) -> CustomerAddressModel | None:
        _ = for_update
        addr = self._state.addresses.get(address_id)
        if addr is None or addr.customer_id != customer_id:
            return None
        return addr

    async def add_address(self, address: CustomerAddressModel) -> CustomerAddressModel:
        self._state.addresses[address.id] = address
        return address

    async def delete_address(self, address: CustomerAddressModel) -> None:
        self._state.addresses.pop(address.id, None)

    async def clear_default_address(self, customer_id: UUID) -> None:
        for addr in self._state.addresses.values():
            if addr.customer_id == customer_id and addr.is_default:
                addr.is_default = False

    async def delete_all_addresses(self, customer_id: UUID) -> int:
        ids = [aid for aid, a in self._state.addresses.items() if a.customer_id == customer_id]
        for aid in ids:
            del self._state.addresses[aid]
        return len(ids)

    async def has_active_orders(self, customer_id: UUID) -> bool:
        return customer_id in self._state.active_orders_customer_ids

    async def delete_user_device_tokens(self, user_id: UUID) -> None:
        _ = user_id

    async def mask_delivery_fulfilments_pii(self, customer_id: UUID, *, masked_at: datetime) -> int:
        _ = (customer_id, masked_at)
        return 0


class _FakeAuditRepo:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._state.audit_logs.append(entry)
        return entry


class _StubAuthService:
    def __init__(self, state: _MemoryState) -> None:
        self._state = state

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        user = self._state.users[user_id]
        return AuthenticatedUserResponse(
            id=user.id,
            email=user.email,
            role=UserRole(user.role),
            is_active=user.is_active,
            email_verified_at=user.email_verified_at,
            created_at=user.created_at,
        )


def _create_customers_client() -> tuple[AsyncClient, _MemoryState, UUID, UUID, str]:
    settings = Settings(app_env="test")
    app = create_app(settings)
    state = _MemoryState()
    now = datetime.now(UTC)

    user = UserModel(
        id=uuid4(),
        email="shopper@example.ie",
        password_hash="hashed",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    profile = CustomerProfileModel(
        id=uuid4(),
        user_id=user.id,
        first_name="Claire",
        last_name="Daly",
        phone="+353871234567",
        default_substitution_pref=SubstitutionPreference.ALLOW_SIMILAR.value,
        marketing_opt_in=False,
        created_at=now,
        updated_at=now,
    )
    state.users[user.id] = user
    state.profiles[user.id] = profile

    customer_service = CustomerService(
        uow_factory=lambda: _FakeUoW(),  # type: ignore[arg-type,return-value]
        customer_repo_factory=lambda _s: _FakeCustomerRepo(state),
        auth_repo_factory=lambda _s: _FakeAuthRepo(state),
        audit_repo_factory=lambda _s: _FakeAuditRepo(state),
        clock=lambda: now,
    )
    app.dependency_overrides[get_auth_service] = lambda: _StubAuthService(state)
    app.dependency_overrides[get_customer_service] = lambda: customer_service

    token = create_access_token(
        subject=str(user.id),
        role=UserRole.CUSTOMER,
        settings=settings,
        now=now,
    )
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
    return client, state, user.id, profile.id, token


@pytest.mark.api
async def test_customer_profile_and_address_crud_http_contract() -> None:
    client, state, _uid, profile_id, token = _create_customers_client()
    headers = {"Authorization": f"Bearer {token}"}

    async with client:
        assert (await client.get("/api/v1/customers/me")).status_code == 401

        get_me = await client.get("/api/v1/customers/me", headers=headers)
        assert get_me.status_code == 200
        assert get_me.json()["email"] == "shopper@example.ie"

        patch_me = await client.patch(
            "/api/v1/customers/me",
            json={"phone": "+353870001111", "default_substitution_pref": "REFUND"},
            headers=headers,
        )
        assert patch_me.status_code == 200
        assert patch_me.json()["phone"] == "+353870001111"
        assert patch_me.json()["default_substitution_pref"] == "REFUND"

        bad_eircode = await client.post(
            "/api/v1/customers/me/addresses",
            json={
                "label": "Home",
                "line_1": "1 O'Connell St",
                "city": "Dublin",
                "county": "Dublin",
                "eircode": "INVALID",
            },
            headers=headers,
        )
        assert bad_eircode.status_code == 422

        addr1_resp = await client.post(
            "/api/v1/customers/me/addresses",
            json={
                "label": "Home",
                "line_1": "1 O'Connell St",
                "city": "Dublin",
                "county": "Dublin",
                "eircode": "d01f5p2",
                "is_default": True,
            },
            headers=headers,
        )
        assert addr1_resp.status_code == 201
        addr1_id = addr1_resp.json()["id"]
        assert addr1_resp.json()["eircode"] == "D01 F5P2"
        assert addr1_resp.json()["is_default"] is True

        patch_addr = await client.patch(
            f"/api/v1/customers/me/addresses/{addr1_id}",
            json={"eircode": " d02  x285 "},
            headers=headers,
        )
        assert patch_addr.status_code == 200
        assert patch_addr.json()["eircode"] == "D02 X285"

        # Active orders block GDPR deletion with 409 ACTIVE_ORDERS_EXIST
        state.active_orders_customer_ids.add(profile_id)
        blocked_del = await client.delete("/api/v1/customers/me", headers=headers)
        assert blocked_del.status_code == 409
        assert blocked_del.json()["error"]["code"] == "ACTIVE_ORDERS_EXIST"

        state.active_orders_customer_ids.clear()
        del_addr = await client.delete(
            f"/api/v1/customers/me/addresses/{addr1_id}",
            headers=headers,
        )
        assert del_addr.status_code == 204

        del_me = await client.delete(
            "/api/v1/customers/me",
            headers={**headers, "X-Request-ID": "req-gdpr-http-1"},
        )
        assert del_me.status_code == 204
        assert state.audit_logs[0].request_id == "req-gdpr-http-1"
