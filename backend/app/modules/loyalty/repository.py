from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLogModel
from app.modules.auth.models import UserModel
from app.modules.customers.models import CustomerProfileModel
from app.modules.loyalty.models import (
    LoyaltyAccountModel,
    LoyaltyConfigModel,
    LoyaltyTransactionModel,
    LoyaltyTransactionType,
)
from app.modules.orders.models import OrderItemModel, OrderModel
from app.modules.payments.models import PaymentModel, RefundModel, RefundStatus
from app.modules.returns_refunds.models import RefundRequestItemModel, RefundRequestModel


class LoyaltyRepository(Protocol):
    async def get_config(self, *, for_update: bool = False) -> LoyaltyConfigModel | None: ...

    async def ensure_config(
        self, *, now: datetime, for_update: bool = False
    ) -> LoyaltyConfigModel: ...

    async def get_customer_profile_by_user_id(
        self, user_id: UUID
    ) -> CustomerProfileModel | None: ...

    async def get_customer_profile_by_id(
        self, customer_id: UUID
    ) -> CustomerProfileModel | None: ...

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None: ...

    async def get_account_by_customer_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> LoyaltyAccountModel | None: ...

    async def ensure_account(
        self, customer_id: UUID, *, now: datetime, for_update: bool = False
    ) -> LoyaltyAccountModel: ...

    async def add_transaction(self, txn: LoyaltyTransactionModel) -> LoyaltyTransactionModel: ...

    async def get_order_transaction_by_type(
        self,
        order_id: UUID,
        transaction_type: LoyaltyTransactionType,
        *,
        for_update: bool = False,
    ) -> LoyaltyTransactionModel | None: ...

    async def get_order_for_update(self, order_id: UUID) -> OrderModel | None: ...

    async def get_earn_reversal_by_refund_id(
        self, refund_id: UUID, *, for_update: bool = False
    ) -> LoyaltyTransactionModel | None: ...

    async def list_earn_reversals_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[LoyaltyTransactionModel]: ...

    async def get_admin_adjustment_by_idempotency(
        self, customer_id: UUID, idempotency_key: str
    ) -> LoyaltyTransactionModel | None: ...

    async def list_transactions_for_customer(
        self,
        customer_id: UUID,
        *,
        transaction_type: LoyaltyTransactionType | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[LoyaltyTransactionModel], int]: ...

    async def list_admin_customer_wallets(
        self,
        *,
        query: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[tuple[CustomerProfileModel, UserModel, LoyaltyAccountModel | None]], int]: ...

    async def get_payment_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PaymentModel | None: ...

    async def list_succeeded_refunds_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[RefundModel]: ...

    async def list_refund_requests_by_refund_ids(
        self, refund_ids: list[UUID]
    ) -> dict[UUID, list[RefundRequestItemModel]]: ...

    async def list_order_items_by_ids(self, item_ids: list[UUID]) -> dict[UUID, OrderItemModel]: ...

    async def add_audit_log(self, entry: AuditLogModel) -> None: ...


class SqlAlchemyLoyaltyRepository:
    """Async SQLAlchemy repository backing loyalty configuration, wallets, and ledger."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_config(self, *, for_update: bool = False) -> LoyaltyConfigModel | None:
        stmt = select(LoyaltyConfigModel).where(LoyaltyConfigModel.id == 1)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def ensure_config(self, *, now: datetime, for_update: bool = False) -> LoyaltyConfigModel:
        existing = await self.get_config(for_update=for_update)
        if existing is not None:
            return existing

        dialect_name = self._session.bind.dialect.name if self._session.bind else ""
        if dialect_name == "postgresql":
            stmt = (
                pg_insert(LoyaltyConfigModel)
                .values(
                    id=1,
                    is_enabled=True,
                    earn_points_per_eur=Decimal("1.00"),
                    redeem_points_per_eur=100,
                    min_redeem_points=100,
                    max_redeem_pct_of_merchandise=50,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=[LoyaltyConfigModel.id])
            )
            await self._session.execute(stmt)
        else:
            self._session.add(
                LoyaltyConfigModel(
                    id=1,
                    is_enabled=True,
                    earn_points_per_eur=Decimal("1.00"),
                    redeem_points_per_eur=100,
                    min_redeem_points=100,
                    max_redeem_pct_of_merchandise=50,
                    updated_at=now,
                )
            )
            await self._session.flush()

        resolved = await self.get_config(for_update=for_update)
        assert resolved is not None
        return resolved

    async def get_customer_profile_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.user_id == user_id)
        return (await self._session.scalars(stmt)).first()

    async def get_customer_profile_by_id(self, customer_id: UUID) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.id == customer_id)
        return (await self._session.scalars(stmt)).first()

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None:
        stmt = select(UserModel).where(UserModel.id == user_id)
        return (await self._session.scalars(stmt)).first()

    async def get_account_by_customer_id(
        self, customer_id: UUID, *, for_update: bool = False
    ) -> LoyaltyAccountModel | None:
        stmt = select(LoyaltyAccountModel).where(LoyaltyAccountModel.customer_id == customer_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def ensure_account(
        self, customer_id: UUID, *, now: datetime, for_update: bool = False
    ) -> LoyaltyAccountModel:
        existing = await self.get_account_by_customer_id(customer_id, for_update=for_update)
        if existing is not None:
            return existing

        dialect_name = self._session.bind.dialect.name if self._session.bind else ""
        if dialect_name == "postgresql":
            stmt = (
                pg_insert(LoyaltyAccountModel)
                .values(
                    customer_id=customer_id,
                    points_balance=0,
                    lifetime_points_earned=0,
                    lifetime_points_redeemed=0,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(index_elements=[LoyaltyAccountModel.customer_id])
            )
            await self._session.execute(stmt)
        else:
            self._session.add(
                LoyaltyAccountModel(
                    customer_id=customer_id,
                    points_balance=0,
                    lifetime_points_earned=0,
                    lifetime_points_redeemed=0,
                    version=1,
                    created_at=now,
                    updated_at=now,
                )
            )
            await self._session.flush()

        account = await self.get_account_by_customer_id(customer_id, for_update=for_update)
        assert account is not None
        return account

    async def add_transaction(self, txn: LoyaltyTransactionModel) -> LoyaltyTransactionModel:
        self._session.add(txn)
        return txn

    async def get_order_for_update(self, order_id: UUID) -> OrderModel | None:
        stmt = (
            select(OrderModel)
            .where(OrderModel.id == order_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.scalars(stmt)).first()

    async def get_order_transaction_by_type(
        self,
        order_id: UUID,
        transaction_type: LoyaltyTransactionType,
        *,
        for_update: bool = False,
    ) -> LoyaltyTransactionModel | None:
        stmt = select(LoyaltyTransactionModel).where(
            LoyaltyTransactionModel.order_id == order_id,
            LoyaltyTransactionModel.transaction_type == transaction_type.value,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def get_earn_reversal_by_refund_id(
        self, refund_id: UUID, *, for_update: bool = False
    ) -> LoyaltyTransactionModel | None:
        stmt = select(LoyaltyTransactionModel).where(
            LoyaltyTransactionModel.refund_id == refund_id,
            LoyaltyTransactionModel.transaction_type == LoyaltyTransactionType.EARN_REVERSAL.value,
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_earn_reversals_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[LoyaltyTransactionModel]:
        stmt = (
            select(LoyaltyTransactionModel)
            .where(
                LoyaltyTransactionModel.order_id == order_id,
                LoyaltyTransactionModel.transaction_type
                == LoyaltyTransactionType.EARN_REVERSAL.value,
            )
            .order_by(LoyaltyTransactionModel.created_at.asc(), LoyaltyTransactionModel.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())

    async def get_admin_adjustment_by_idempotency(
        self, customer_id: UUID, idempotency_key: str
    ) -> LoyaltyTransactionModel | None:
        stmt = select(LoyaltyTransactionModel).where(
            LoyaltyTransactionModel.customer_id == customer_id,
            LoyaltyTransactionModel.transaction_type
            == LoyaltyTransactionType.ADMIN_ADJUSTMENT.value,
            LoyaltyTransactionModel.idempotency_key == idempotency_key,
        )
        return (await self._session.scalars(stmt)).first()

    async def list_transactions_for_customer(
        self,
        customer_id: UUID,
        *,
        transaction_type: LoyaltyTransactionType | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[LoyaltyTransactionModel], int]:
        filters = [LoyaltyTransactionModel.customer_id == customer_id]
        if transaction_type is not None:
            filters.append(LoyaltyTransactionModel.transaction_type == transaction_type.value)

        total = int(
            await self._session.scalar(
                select(func.count(LoyaltyTransactionModel.id)).where(*filters)
            )
            or 0
        )
        rows = list(
            (
                await self._session.scalars(
                    select(LoyaltyTransactionModel)
                    .where(*filters)
                    .order_by(LoyaltyTransactionModel.created_at.desc())
                    .limit(limit)
                    .offset(offset)
                )
            ).all()
        )
        return rows, total

    async def list_admin_customer_wallets(
        self,
        *,
        query: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[tuple[CustomerProfileModel, UserModel, LoyaltyAccountModel | None]], int]:
        base = (
            select(CustomerProfileModel, UserModel, LoyaltyAccountModel)
            .join(UserModel, CustomerProfileModel.user_id == UserModel.id)
            .outerjoin(
                LoyaltyAccountModel,
                LoyaltyAccountModel.customer_id == CustomerProfileModel.id,
            )
            .where(CustomerProfileModel.anonymized_at.is_(None))
        )
        count_stmt = (
            select(func.count(CustomerProfileModel.id))
            .select_from(CustomerProfileModel)
            .join(UserModel, CustomerProfileModel.user_id == UserModel.id)
            .where(CustomerProfileModel.anonymized_at.is_(None))
        )

        clean_query = query.strip() if query else ""
        if clean_query:
            pattern = f"%{clean_query}%"
            search_filter = or_(
                UserModel.email.ilike(pattern),
                CustomerProfileModel.first_name.ilike(pattern),
                CustomerProfileModel.last_name.ilike(pattern),
            )
            base = base.where(search_filter)
            count_stmt = count_stmt.where(search_filter)

        total = int(await self._session.scalar(count_stmt) or 0)
        rows = (
            await self._session.execute(
                base.order_by(
                    func.coalesce(LoyaltyAccountModel.points_balance, 0).desc(),
                    CustomerProfileModel.created_at.desc(),
                )
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return [(row[0], row[1], row[2]) for row in rows], total

    async def get_payment_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> PaymentModel | None:
        stmt = select(PaymentModel).where(PaymentModel.order_id == order_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_succeeded_refunds_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[RefundModel]:
        stmt = (
            select(RefundModel)
            .where(
                RefundModel.order_id == order_id,
                RefundModel.status == RefundStatus.SUCCEEDED.value,
            )
            .order_by(RefundModel.created_at.asc(), RefundModel.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())

    async def list_refund_requests_by_refund_ids(
        self, refund_ids: list[UUID]
    ) -> dict[UUID, list[RefundRequestItemModel]]:
        if not refund_ids:
            return {}
        requests = list(
            (
                await self._session.scalars(
                    select(RefundRequestModel).where(RefundRequestModel.refund_id.in_(refund_ids))
                )
            ).all()
        )
        if not requests:
            return {}
        req_to_refund: dict[UUID, UUID] = {
            req.id: req.refund_id for req in requests if req.refund_id is not None
        }
        items = list(
            (
                await self._session.scalars(
                    select(RefundRequestItemModel).where(
                        RefundRequestItemModel.refund_request_id.in_(list(req_to_refund.keys()))
                    )
                )
            ).all()
        )
        grouped: dict[UUID, list[RefundRequestItemModel]] = {}
        for item in items:
            ref_id = req_to_refund.get(item.refund_request_id)
            if ref_id is not None:
                grouped.setdefault(ref_id, []).append(item)
        return grouped

    async def list_order_items_by_ids(self, item_ids: list[UUID]) -> dict[UUID, OrderItemModel]:
        if not item_ids:
            return {}
        items = list(
            (
                await self._session.scalars(
                    select(OrderItemModel).where(OrderItemModel.id.in_(item_ids))
                )
            ).all()
        )
        return {item.id: item for item in items}

    async def add_audit_log(self, entry: AuditLogModel) -> None:
        self._session.add(entry)
