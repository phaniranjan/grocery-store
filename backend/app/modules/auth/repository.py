from typing import Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import RefreshTokenModel, UserModel


class AuthRepository(Protocol):
    """Persistence contract for authentication entities (never owns transactions)."""

    async def get_user_by_email(self, email: str) -> UserModel | None: ...

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None: ...

    async def add_user(self, user: UserModel) -> UserModel: ...

    async def add_refresh_token(self, token: RefreshTokenModel) -> RefreshTokenModel: ...


class SqlAlchemyAuthRepository:
    """Async SQLAlchemy repository for users and refresh tokens."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_user_by_email(self, email: str) -> UserModel | None:
        stmt = select(UserModel).where(UserModel.email == email)
        return (await self._session.scalars(stmt)).first()

    async def get_user_by_id(self, user_id: UUID) -> UserModel | None:
        stmt = select(UserModel).where(UserModel.id == user_id)
        return (await self._session.scalars(stmt)).first()

    async def add_user(self, user: UserModel) -> UserModel:
        self._session.add(user)
        await self._session.flush()
        return user

    async def add_refresh_token(self, token: RefreshTokenModel) -> RefreshTokenModel:
        self._session.add(token)
        await self._session.flush()
        return token
