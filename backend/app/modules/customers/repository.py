from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import bindparam, delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.customers.models import CustomerAddressModel, CustomerProfileModel

_ACTIVE_ORDER_STATUSES = (
    "PENDING_PAYMENT",
    "CONFIRMED",
    "PICKING",
    "PACKED",
    "OUT_FOR_DELIVERY",
    "READY_FOR_COLLECTION",
)

_ACTIVE_ORDERS_EXISTS_SQL = text(
    "SELECT EXISTS (SELECT 1 FROM orders WHERE customer_id = :customer_id AND status IN :statuses)"
).bindparams(bindparam("statuses", expanding=True))

_DELETE_DEVICE_TOKENS_SQL = text("DELETE FROM device_tokens WHERE user_id = :user_id")

_MASK_DELIVERY_FULFILMENTS_PII_SQL = text(
    """
    UPDATE delivery_fulfilments AS df
    SET
        recipient_name = '[REDACTED]',
        phone = '[REDACTED]',
        line_1 = '[REDACTED]',
        line_2 = NULL,
        city = '[REDACTED]',
        county = '[REDACTED]',
        eircode = '[REDACTED]',
        delivery_notes = NULL,
        pii_masked_at = :masked_at
    FROM orders AS o
    WHERE df.order_id = o.id
      AND o.customer_id = :customer_id
      AND df.pii_masked_at IS NULL
    RETURNING df.id
    """
)


class CustomerProfileRepository(Protocol):
    """Persistence contract for customer profiles and addresses (never owns transactions)."""

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel: ...

    async def get_by_user_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> CustomerProfileModel | None: ...

    async def list_addresses(self, customer_id: UUID) -> list[CustomerAddressModel]: ...

    async def get_address_by_id(
        self,
        address_id: UUID,
        *,
        customer_id: UUID,
        for_update: bool = False,
    ) -> CustomerAddressModel | None: ...

    async def add_address(self, address: CustomerAddressModel) -> CustomerAddressModel: ...

    async def delete_address(self, address: CustomerAddressModel) -> None: ...

    async def clear_default_address(self, customer_id: UUID) -> None: ...

    async def delete_all_addresses(self, customer_id: UUID) -> int: ...

    async def has_active_orders(self, customer_id: UUID) -> bool: ...

    async def delete_user_device_tokens(self, user_id: UUID) -> None: ...

    async def mask_delivery_fulfilments_pii(
        self,
        customer_id: UUID,
        *,
        masked_at: datetime,
    ) -> int: ...


class SqlAlchemyCustomerProfileRepository:
    """Async SQLAlchemy repository for customer profiles and delivery addresses."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        self._session.add(profile)
        await self._session.flush()
        return profile

    async def get_by_user_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.user_id == user_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def list_addresses(self, customer_id: UUID) -> list[CustomerAddressModel]:
        stmt = (
            select(CustomerAddressModel)
            .where(CustomerAddressModel.customer_id == customer_id)
            .order_by(CustomerAddressModel.is_default.desc(), CustomerAddressModel.created_at.asc())
        )
        return list((await self._session.scalars(stmt)).all())

    async def get_address_by_id(
        self,
        address_id: UUID,
        *,
        customer_id: UUID,
        for_update: bool = False,
    ) -> CustomerAddressModel | None:
        stmt = select(CustomerAddressModel).where(
            CustomerAddressModel.id == address_id,
            CustomerAddressModel.customer_id == customer_id,
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def add_address(self, address: CustomerAddressModel) -> CustomerAddressModel:
        self._session.add(address)
        await self._session.flush()
        return address

    async def delete_address(self, address: CustomerAddressModel) -> None:
        await self._session.delete(address)
        await self._session.flush()

    async def clear_default_address(self, customer_id: UUID) -> None:
        stmt = (
            update(CustomerAddressModel)
            .where(
                CustomerAddressModel.customer_id == customer_id,
                CustomerAddressModel.is_default.is_(True),
            )
            .values(is_default=False)
        )
        await self._session.execute(stmt)
        await self._session.flush()

    async def delete_all_addresses(self, customer_id: UUID) -> int:
        stmt = (
            delete(CustomerAddressModel)
            .where(CustomerAddressModel.customer_id == customer_id)
            .returning(CustomerAddressModel.id)
        )
        deleted_ids = list((await self._session.scalars(stmt)).all())
        await self._session.flush()
        return len(deleted_ids)

    async def has_active_orders(self, customer_id: UUID) -> bool:
        exists_flag = await self._session.scalar(
            _ACTIVE_ORDERS_EXISTS_SQL,
            {"customer_id": customer_id, "statuses": list(_ACTIVE_ORDER_STATUSES)},
        )
        return bool(exists_flag)

    async def delete_user_device_tokens(self, user_id: UUID) -> None:
        await self._session.execute(_DELETE_DEVICE_TOKENS_SQL, {"user_id": user_id})
        await self._session.flush()

    async def mask_delivery_fulfilments_pii(
        self,
        customer_id: UUID,
        *,
        masked_at: datetime,
    ) -> int:
        masked_ids = list(
            (
                await self._session.scalars(
                    _MASK_DELIVERY_FULFILMENTS_PII_SQL,
                    {"customer_id": customer_id, "masked_at": masked_at},
                )
            ).all()
        )
        await self._session.flush()
        return len(masked_ids)
