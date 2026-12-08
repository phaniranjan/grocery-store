from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from uuid import UUID, uuid4

import pytest
from app.core.security import UserRole, create_access_token
from app.main import create_app
from app.modules.audit.models import AuditLogModel
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.models import UserModel
from app.modules.auth.schemas import AuthenticatedUserResponse
from app.modules.customers.models import CustomerProfileModel
from app.modules.loyalty.dependencies import get_loyalty_service
from app.modules.loyalty.models import (
    LoyaltyAccountModel,
    LoyaltyConfigModel,
    LoyaltyTransactionModel,
    LoyaltyTransactionType,
)
from app.modules.loyalty.service import LoyaltyService
from app.modules.orders.models import OrderItemModel, OrderModel
from app.modules.payments.models import PaymentModel, RefundModel
from app.modules.returns_refunds.models import RefundRequestItemModel
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


class _FakeUoW:
    def __init__(self) -> None:
        self.session: object = object()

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
        return None

    async def rollback(self) -> None:
        return None


class _MemoryLoyaltyState:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.users: dict[UUID, UserModel] = {}
        self.profiles_by_id: dict[UUID, CustomerProfileModel] = {}
        self.accounts_by_customer: dict[UUID, LoyaltyAccountModel] = {}
        self.transactions: list[LoyaltyTransactionModel] = []
        self.audit_logs: list[AuditLogModel] = []
        self.config: LoyaltyConfigModel = LoyaltyConfigModel(
            id=1,
            is_enabled=True,
            earn_points_per_eur=Decimal("1.00"),
            redeem_points_per_eur=100,
            min_redeem_points=100,
            max_redeem_pct_of_merchandise=50,
            updated_at=now,
        )


class _MemoryLoyaltyRepo:
    def __init__(self, state: _MemoryLoyaltyState) -> None:
        self._state = state

    async def get_config(self, *, for_update: bool = False) -> LoyaltyConfigModel | None:
        _ = for_update
        return self._state.config

    async def ensure_config(self, *, now: datetime, for_update: bool = False) -> LoyaltyConfigModel:
        _ = (now, for_update)
        return self._state.config

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        for profile in self._state.profiles_by_id.values():
            if profile.user_id == user_id:
                return profile
        return None

    async def get_customer_profile_by_id(self, customer_id: UUID) -> CustomerProfileModel | None:
        return self._state.profiles_by_id.get(customer_id)

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None:
        return self._state.users.get(user_id)

    async def get_account_by_customer_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> LoyaltyAccountModel | None:
        _ = for_update
        return self._state.accounts_by_customer.get(customer_id)

    async def ensure_account(
        self, customer_id: UUID, *, now: datetime, for_update: bool = False
    ) -> LoyaltyAccountModel:
        _ = for_update
        existing = self._state.accounts_by_customer.get(customer_id)
        if existing is not None:
            return existing
        acct = LoyaltyAccountModel(
            id=uuid4(),
            customer_id=customer_id,
            points_balance=0,
            lifetime_points_earned=0,
            lifetime_points_redeemed=0,
            version=1,
            created_at=now,
            updated_at=now,
        )
        self._state.accounts_by_customer[customer_id] = acct
        return acct

    async def add_transaction(self, txn: LoyaltyTransactionModel) -> LoyaltyTransactionModel:
        self._state.transactions.append(txn)
        return txn

    async def get_order_transaction_by_type(
        self,
        order_id: UUID,
        transaction_type: LoyaltyTransactionType,
        *,
        for_update: bool = False,
    ) -> LoyaltyTransactionModel | None:
        _ = for_update
        for txn in self._state.transactions:
            if txn.order_id == order_id and txn.transaction_type == transaction_type.value:
                return txn
        return None

    async def get_order_for_update(self, order_id: UUID) -> OrderModel | None:
        _ = order_id
        return None

    async def get_earn_reversal_by_refund_id(
        self, refund_id: UUID, *, for_update: bool = False
    ) -> LoyaltyTransactionModel | None:
        _ = for_update
        for txn in self._state.transactions:
            if (
                txn.refund_id == refund_id
                and txn.transaction_type == LoyaltyTransactionType.EARN_REVERSAL.value
            ):
                return txn
        return None

    async def list_earn_reversals_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[LoyaltyTransactionModel]:
        _ = for_update
        return [
            txn
            for txn in self._state.transactions
            if txn.order_id == order_id
            and txn.transaction_type == LoyaltyTransactionType.EARN_REVERSAL.value
        ]

    async def get_admin_adjustment_by_idempotency(
        self, customer_id: UUID, idempotency_key: str
    ) -> LoyaltyTransactionModel | None:
        for txn in self._state.transactions:
            if (
                txn.customer_id == customer_id
                and txn.transaction_type == LoyaltyTransactionType.ADMIN_ADJUSTMENT.value
                and txn.idempotency_key == idempotency_key
            ):
                return txn
        return None

    async def list_transactions_for_customer(
        self,
        customer_id: UUID,
        *,
        transaction_type: LoyaltyTransactionType | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[LoyaltyTransactionModel], int]:
        rows = [
            txn
            for txn in self._state.transactions
            if txn.customer_id == customer_id
            and (transaction_type is None or txn.transaction_type == transaction_type.value)
        ]
        rows.sort(key=lambda t: t.created_at, reverse=True)
        return rows[offset : offset + limit], len(rows)

    async def list_admin_customer_wallets(
        self,
        *,
        query: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[tuple[CustomerProfileModel, UserModel, LoyaltyAccountModel | None]], int]:
        needle = query.strip().lower() if query else ""
        results: list[tuple[CustomerProfileModel, UserModel, LoyaltyAccountModel | None]] = []
        for profile in self._state.profiles_by_id.values():
            if profile.anonymized_at is not None:
                continue
            user = self._state.users.get(profile.user_id)
            if user is None:
                continue
            if needle and (
                needle not in user.email.lower()
                and needle not in profile.first_name.lower()
                and needle not in profile.last_name.lower()
            ):
                continue
            results.append((profile, user, self._state.accounts_by_customer.get(profile.id)))
        return results[offset : offset + limit], len(results)

    async def get_payment_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PaymentModel | None:
        _ = (order_id, for_update)
        return None

    async def list_succeeded_refunds_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[RefundModel]:
        _ = (order_id, for_update)
        return []

    async def list_refund_requests_by_refund_ids(
        self, refund_ids: list[UUID]
    ) -> dict[UUID, list[RefundRequestItemModel]]:
        _ = refund_ids
        return {}

    async def list_order_items_by_ids(self, item_ids: list[UUID]) -> dict[UUID, OrderItemModel]:
        _ = item_ids
        return {}

    async def add_audit_log(self, entry: AuditLogModel) -> None:
        self._state.audit_logs.append(entry)


class _StubAuthService:
    def __init__(self, users_by_id: dict[UUID, UserModel]) -> None:
        self._users = users_by_id

    async def get_authenticated_user(self, user_id: UUID) -> AuthenticatedUserResponse:
        user = self._users[user_id]
        return AuthenticatedUserResponse(
            id=user.id,
            email=user.email,
            role=UserRole(user.role),
            is_active=user.is_active,
            email_verified_at=None,
            created_at=user.created_at,
        )


@pytest.mark.api
async def test_loyalty_rbac_config_and_idempotent_admin_adjustments() -> None:
    app: FastAPI = create_app()
    settings = app.state.settings
    now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    state = _MemoryLoyaltyState(now)

    cust_user_id = uuid4()
    cust_profile_id = uuid4()
    picker_id = uuid4()
    manager_id = uuid4()

    state.users[cust_user_id] = UserModel(
        id=cust_user_id,
        email="alice.loyalty@grocerystore.ie",
        password_hash="h",
        role=UserRole.CUSTOMER.value,
        is_active=True,
        created_at=now,
    )
    state.users[picker_id] = UserModel(
        id=picker_id,
        email="picker@grocerystore.ie",
        password_hash="h",
        role=UserRole.PICKER_STAFF.value,
        is_active=True,
        created_at=now,
    )
    state.users[manager_id] = UserModel(
        id=manager_id,
        email="manager@grocerystore.ie",
        password_hash="h",
        role=UserRole.STORE_MANAGER.value,
        is_active=True,
        created_at=now,
    )
    state.profiles_by_id[cust_profile_id] = CustomerProfileModel(
        id=cust_profile_id,
        user_id=cust_user_id,
        first_name="Alice",
        last_name="Loyalty",
        phone="+353871234567",
    )

    service = LoyaltyService(
        uow_factory=_FakeUoW,  # type: ignore[arg-type]
        repo_factory=lambda _s: _MemoryLoyaltyRepo(state),
        now_fn=lambda: now,
    )
    app.dependency_overrides[get_auth_service] = lambda: _StubAuthService(state.users)
    app.dependency_overrides[get_loyalty_service] = lambda: service

    def _headers(uid: UUID, *, idem: str | None = None) -> dict[str, str]:
        user = state.users[uid]
        token = create_access_token(
            subject=str(user.id),
            role=UserRole(user.role),
            settings=settings,
        )
        out = {"Authorization": f"Bearer {token}"}
        if idem:
            out["Idempotency-Key"] = idem
        return out

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Anonymous is blocked
        unauth_resp = await client.get("/api/v1/loyalty/account")
        assert unauth_resp.status_code == 401

        # PICKER_STAFF and CUSTOMER are denied all admin loyalty endpoints (403)
        for denied_id in (cust_user_id, picker_id):
            assert (
                await client.get("/api/v1/admin/loyalty/config", headers=_headers(denied_id))
            ).status_code == 403
            assert (
                await client.patch(
                    "/api/v1/admin/loyalty/config",
                    headers=_headers(denied_id),
                    json={"earn_points_per_eur": "2.00"},
                )
            ).status_code == 403
            assert (
                await client.get("/api/v1/admin/loyalty/customers", headers=_headers(denied_id))
            ).status_code == 403
            assert (
                await client.post(
                    f"/api/v1/admin/loyalty/customers/{cust_profile_id}/adjustments",
                    headers=_headers(denied_id, idem="adj-denied"),
                    json={"points_delta": 100, "reason": "Unauthorized bonus"},
                )
            ).status_code == 403

        # STORE_MANAGER updates loyalty config -> AuditLog appended
        cfg_resp = await client.patch(
            "/api/v1/admin/loyalty/config",
            headers=_headers(manager_id),
            json={
                "earn_points_per_eur": "2.00",
                "redeem_points_per_eur": 100,
                "min_redeem_points": 200,
                "max_redeem_pct_of_merchandise": 60,
            },
        )
        assert cfg_resp.status_code == 200
        assert cfg_resp.json()["earn_points_per_eur"] == "2.00"
        assert cfg_resp.json()["min_redeem_points"] == 200
        assert len(state.audit_logs) == 1
        assert state.audit_logs[0].action == "LOYALTY_CONFIG_UPDATED"

        # STORE_MANAGER credits 500 pts with Idempotency-Key; replay is idempotent, mismatch -> 409
        adj_resp = await client.post(
            f"/api/v1/admin/loyalty/customers/{cust_profile_id}/adjustments",
            headers=_headers(manager_id, idem="adj-alice-1"),
            json={"points_delta": 500, "reason": "Goodwill service recovery"},
        )
        assert adj_resp.status_code == 201
        assert adj_resp.json()["points_delta"] == 500
        assert adj_resp.json()["balance_after"] == 500

        replay_resp = await client.post(
            f"/api/v1/admin/loyalty/customers/{cust_profile_id}/adjustments",
            headers=_headers(manager_id, idem="adj-alice-1"),
            json={"points_delta": 500, "reason": "Goodwill service recovery"},
        )
        assert replay_resp.status_code == 201
        assert replay_resp.json()["id"] == adj_resp.json()["id"]

        conflict_resp = await client.post(
            f"/api/v1/admin/loyalty/customers/{cust_profile_id}/adjustments",
            headers=_headers(manager_id, idem="adj-alice-1"),
            json={"points_delta": 750, "reason": "Different payload"},
        )
        assert conflict_resp.status_code == 422
        assert conflict_resp.json()["error"]["code"] == "IDEMPOTENCY_KEY_CONFLICT"

        # Debit below zero rejected
        over_debit_resp = await client.post(
            f"/api/v1/admin/loyalty/customers/{cust_profile_id}/adjustments",
            headers=_headers(manager_id, idem="adj-alice-overdebit"),
            json={"points_delta": -600, "reason": "Invalid over-debit"},
        )
        assert over_debit_resp.status_code == 409

        # Customer reads balance & ledger
        wallet_resp = await client.get("/api/v1/loyalty/account", headers=_headers(cust_user_id))
        assert wallet_resp.status_code == 200
        assert wallet_resp.json()["points_balance"] == 500
        assert wallet_resp.json()["estimated_redeemable_eur"] == "5.00"

        txns_resp = await client.get("/api/v1/loyalty/transactions", headers=_headers(cust_user_id))
        assert txns_resp.status_code == 200
        assert txns_resp.json()["total"] == 1
        assert txns_resp.json()["items"][0]["transaction_type"] == "ADMIN_ADJUSTMENT"

        # Manager searches customer list and views detail
        search_resp = await client.get(
            "/api/v1/admin/loyalty/customers?q=Alice",
            headers=_headers(manager_id),
        )
        assert search_resp.status_code == 200
        assert search_resp.json()["total"] == 1
        assert search_resp.json()["items"][0]["points_balance"] == 500

        detail_resp = await client.get(
            f"/api/v1/admin/loyalty/customers/{cust_profile_id}",
            headers=_headers(manager_id),
        )
        assert detail_resp.status_code == 200
        assert detail_resp.json()["total_transactions"] == 1
