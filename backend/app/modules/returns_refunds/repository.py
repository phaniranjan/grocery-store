from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.catalogue.models import ProductModel
from app.modules.orders.models import OrderModel, SubstitutionRecordModel
from app.modules.orders.repository import SqlAlchemyOrdersRepository
from app.modules.payments.models import PaymentModel, RefundModel
from app.modules.payments.repository import PaymentWebhookRepository
from app.modules.returns_refunds.models import (
    RefundRequestItemModel,
    RefundRequestModel,
    ReturnItemModel,
    ReturnRequestModel,
)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class ReturnsRefundsRepository(PaymentWebhookRepository, Protocol):
    """Persistence contract for refund requests, physical returns, and refund ledger."""

    async def get_product_by_id(self, product_id: UUID) -> ProductModel | None: ...

    async def list_substitutions_for_order(
        self, order_id: UUID
    ) -> list[SubstitutionRecordModel]: ...

    async def add_refund_request(self, req: RefundRequestModel) -> RefundRequestModel: ...

    async def add_refund_request_items(self, items: Sequence[RefundRequestItemModel]) -> None: ...

    async def get_refund_request_by_id(
        self, request_id: UUID, *, for_update: bool = False
    ) -> RefundRequestModel | None: ...

    async def get_refund_request_by_refund_id(
        self, refund_id: UUID, *, for_update: bool = False
    ) -> RefundRequestModel | None: ...

    async def list_refund_request_items(
        self, refund_request_id: UUID
    ) -> list[RefundRequestItemModel]: ...

    async def list_refund_request_items_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[tuple[RefundRequestModel, RefundRequestItemModel]]: ...

    async def list_refund_requests(
        self,
        *,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        status: str | None = None,
        requires_return: bool | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[RefundRequestModel], int]: ...

    async def add_return_request(self, ret: ReturnRequestModel) -> ReturnRequestModel: ...

    async def add_return_items(self, items: Sequence[ReturnItemModel]) -> None: ...

    async def get_return_request_by_id(
        self, return_id: UUID, *, for_update: bool = False
    ) -> ReturnRequestModel | None: ...

    async def list_return_items(
        self, return_id: UUID, *, for_update: bool = False
    ) -> list[ReturnItemModel]: ...

    async def list_returns_for_refund_request(
        self, refund_request_id: UUID, *, for_update: bool = False
    ) -> list[ReturnRequestModel]: ...

    async def list_return_requests(
        self,
        *,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ReturnRequestModel], int]: ...

    async def list_return_items_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[tuple[ReturnRequestModel, ReturnItemModel]]: ...

    async def list_refunds_ledger(
        self,
        *,
        order_id: UUID | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[RefundModel, str, str]], int]: ...


class SqlAlchemyReturnsRefundsRepository(SqlAlchemyOrdersRepository):
    """Async SQLAlchemy repository for refund requests, physical returns, and refund ledger."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session)

    async def add_refund_request(self, req: RefundRequestModel) -> RefundRequestModel:
        self._session.add(req)
        return req

    async def add_refund_request_items(self, items: Sequence[RefundRequestItemModel]) -> None:
        for item in items:
            self._session.add(item)

    async def get_refund_request_by_id(
        self, request_id: UUID, *, for_update: bool = False
    ) -> RefundRequestModel | None:
        stmt = select(RefundRequestModel).where(RefundRequestModel.id == request_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def get_refund_request_by_refund_id(
        self, refund_id: UUID, *, for_update: bool = False
    ) -> RefundRequestModel | None:
        stmt = select(RefundRequestModel).where(RefundRequestModel.refund_id == refund_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_refund_request_items(
        self, refund_request_id: UUID
    ) -> list[RefundRequestItemModel]:
        stmt = (
            select(RefundRequestItemModel)
            .where(RefundRequestItemModel.refund_request_id == refund_request_id)
            .order_by(RefundRequestItemModel.id.asc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def list_refund_request_items_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[tuple[RefundRequestModel, RefundRequestItemModel]]:
        stmt = (
            select(RefundRequestModel, RefundRequestItemModel)
            .join(
                RefundRequestItemModel,
                RefundRequestItemModel.refund_request_id == RefundRequestModel.id,
            )
            .where(RefundRequestModel.order_id == order_id)
            .order_by(RefundRequestModel.created_at.asc(), RefundRequestItemModel.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update(of=RefundRequestModel).execution_options(
                populate_existing=True
            )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def list_refund_requests(
        self,
        *,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        status: str | None = None,
        requires_return: bool | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[RefundRequestModel], int]:
        filters: list[ColumnElement[bool]] = []
        if order_id is not None:
            filters.append(RefundRequestModel.order_id == order_id)
        if customer_id is not None:
            filters.append(RefundRequestModel.customer_id == customer_id)
        if status is not None:
            filters.append(RefundRequestModel.status == status)
        if requires_return is not None:
            filters.append(RefundRequestModel.requires_return.is_(requires_return))

        cleaned_q = q.strip() if q else ""
        base = select(RefundRequestModel).join(
            OrderModel, OrderModel.id == RefundRequestModel.order_id
        )
        count_stmt = (
            select(func.count())
            .select_from(RefundRequestModel)
            .join(OrderModel, OrderModel.id == RefundRequestModel.order_id)
        )
        if cleaned_q:
            pattern = f"%{_escape_like(cleaned_q)}%"
            filters.append(
                or_(
                    RefundRequestModel.request_number.ilike(pattern, escape="\\"),
                    RefundRequestModel.reason.ilike(pattern, escape="\\"),
                    OrderModel.order_number.ilike(pattern, escape="\\"),
                )
            )
        if filters:
            base = base.where(*filters)
            count_stmt = count_stmt.where(*filters)

        total = int((await self._session.execute(count_stmt)).scalar_one())
        rows_stmt = (
            base.order_by(RefundRequestModel.created_at.desc(), RefundRequestModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.scalars(rows_stmt)).all())
        return rows, total

    async def add_return_request(self, ret: ReturnRequestModel) -> ReturnRequestModel:
        self._session.add(ret)
        return ret

    async def add_return_items(self, items: Sequence[ReturnItemModel]) -> None:
        for item in items:
            self._session.add(item)

    async def get_return_request_by_id(
        self, return_id: UUID, *, for_update: bool = False
    ) -> ReturnRequestModel | None:
        stmt = select(ReturnRequestModel).where(ReturnRequestModel.id == return_id)
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return (await self._session.scalars(stmt)).first()

    async def list_return_items(
        self, return_id: UUID, *, for_update: bool = False
    ) -> list[ReturnItemModel]:
        stmt = (
            select(ReturnItemModel)
            .where(ReturnItemModel.return_id == return_id)
            .order_by(ReturnItemModel.product_id.asc(), ReturnItemModel.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())

    async def list_returns_for_refund_request(
        self, refund_request_id: UUID, *, for_update: bool = False
    ) -> list[ReturnRequestModel]:
        stmt = (
            select(ReturnRequestModel)
            .where(ReturnRequestModel.refund_request_id == refund_request_id)
            .order_by(ReturnRequestModel.created_at.desc())
        )
        if for_update:
            stmt = stmt.with_for_update().execution_options(populate_existing=True)
        return list((await self._session.scalars(stmt)).all())

    async def list_return_requests(
        self,
        *,
        order_id: UUID | None = None,
        customer_id: UUID | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ReturnRequestModel], int]:
        filters: list[ColumnElement[bool]] = []
        if order_id is not None:
            filters.append(ReturnRequestModel.order_id == order_id)
        if customer_id is not None:
            filters.append(ReturnRequestModel.customer_id == customer_id)
        if status is not None:
            filters.append(ReturnRequestModel.status == status)

        cleaned_q = q.strip() if q else ""
        base = select(ReturnRequestModel).join(
            OrderModel, OrderModel.id == ReturnRequestModel.order_id
        )
        count_stmt = (
            select(func.count())
            .select_from(ReturnRequestModel)
            .join(OrderModel, OrderModel.id == ReturnRequestModel.order_id)
        )
        if cleaned_q:
            pattern = f"%{_escape_like(cleaned_q)}%"
            filters.append(
                or_(
                    ReturnRequestModel.return_number.ilike(pattern, escape="\\"),
                    ReturnRequestModel.reason.ilike(pattern, escape="\\"),
                    OrderModel.order_number.ilike(pattern, escape="\\"),
                )
            )
        if filters:
            base = base.where(*filters)
            count_stmt = count_stmt.where(*filters)

        total = int((await self._session.execute(count_stmt)).scalar_one())
        rows_stmt = (
            base.order_by(ReturnRequestModel.created_at.desc(), ReturnRequestModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = list((await self._session.scalars(rows_stmt)).all())
        return rows, total

    async def list_return_items_for_order(
        self, order_id: UUID, *, for_update: bool = False
    ) -> list[tuple[ReturnRequestModel, ReturnItemModel]]:
        stmt = (
            select(ReturnRequestModel, ReturnItemModel)
            .join(ReturnItemModel, ReturnItemModel.return_id == ReturnRequestModel.id)
            .where(ReturnRequestModel.order_id == order_id)
            .order_by(ReturnRequestModel.created_at.asc(), ReturnItemModel.id.asc())
        )
        if for_update:
            stmt = stmt.with_for_update(of=ReturnRequestModel).execution_options(
                populate_existing=True
            )
        rows = (await self._session.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]

    async def list_refunds_ledger(
        self,
        *,
        order_id: UUID | None = None,
        status: str | None = None,
        q: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[RefundModel, str, str]], int]:
        filters: list[ColumnElement[bool]] = []
        if order_id is not None:
            filters.append(RefundModel.order_id == order_id)
        if status is not None:
            filters.append(RefundModel.status == status)

        cleaned_q = q.strip() if q else ""
        base = (
            select(RefundModel, OrderModel.order_number, PaymentModel.status)
            .join(OrderModel, OrderModel.id == RefundModel.order_id)
            .join(PaymentModel, PaymentModel.id == RefundModel.payment_id)
        )
        count_stmt = (
            select(func.count())
            .select_from(RefundModel)
            .join(OrderModel, OrderModel.id == RefundModel.order_id)
            .join(PaymentModel, PaymentModel.id == RefundModel.payment_id)
        )
        if cleaned_q:
            pattern = f"%{_escape_like(cleaned_q)}%"
            filters.append(
                or_(
                    OrderModel.order_number.ilike(pattern, escape="\\"),
                    RefundModel.reason.ilike(pattern, escape="\\"),
                    RefundModel.stripe_refund_id.ilike(pattern, escape="\\"),
                )
            )
        if filters:
            base = base.where(*filters)
            count_stmt = count_stmt.where(*filters)

        total = int((await self._session.execute(count_stmt)).scalar_one())
        rows_stmt = (
            base.order_by(RefundModel.created_at.desc(), RefundModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(rows_stmt)).all()
        return [(row[0], str(row[1]), str(row[2])) for row in rows], total
