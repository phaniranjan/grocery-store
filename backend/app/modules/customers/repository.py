from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.customers.models import CustomerProfileModel


class CustomerProfileRepository(Protocol):
    """Persistence contract for customer profiles (never owns transactions)."""

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel: ...

    async def get_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None: ...


class SqlAlchemyCustomerProfileRepository:
    """Async SQLAlchemy repository for customer profiles."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_profile(self, profile: CustomerProfileModel) -> CustomerProfileModel:
        self._session.add(profile)
        await self._session.flush()
        return profile

    async def get_by_user_id(self, user_id: UUID) -> CustomerProfileModel | None:
        stmt = select(CustomerProfileModel).where(CustomerProfileModel.user_id == user_id)
        return (await self._session.scalars(stmt)).first()
