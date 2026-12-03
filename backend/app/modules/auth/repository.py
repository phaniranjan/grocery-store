from datetime import datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import PasswordResetTokenModel, RefreshTokenModel, UserModel


class AuthRepository(Protocol):
    """Persistence contract for authentication entities (never owns transactions)."""

    async def get_user_by_email(self, email: str) -> UserModel | None: ...

    async def get_user_by_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> UserModel | None: ...

    async def add_user(self, user: UserModel) -> UserModel: ...

    async def add_refresh_token(self, token: RefreshTokenModel) -> RefreshTokenModel: ...

    async def get_refresh_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> RefreshTokenModel | None: ...

    async def revoke_refresh_token_family(
        self,
        family_id: UUID,
        *,
        revoked_at: datetime,
    ) -> None: ...

    async def revoke_all_user_refresh_tokens(
        self,
        user_id: UUID,
        *,
        revoked_at: datetime,
    ) -> None: ...

    async def add_password_reset_token(
        self,
        token: PasswordResetTokenModel,
    ) -> PasswordResetTokenModel: ...

    async def get_password_reset_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> PasswordResetTokenModel | None: ...


class SqlAlchemyAuthRepository:
    """Async SQLAlchemy repository for users, refresh tokens, and password reset tokens."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_user_by_email(self, email: str) -> UserModel | None:
        stmt = select(UserModel).where(UserModel.email == email)
        return (await self._session.scalars(stmt)).first()

    async def get_user_by_id(
        self,
        user_id: UUID,
        *,
        for_update: bool = False,
    ) -> UserModel | None:
        stmt = select(UserModel).where(UserModel.id == user_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def add_user(self, user: UserModel) -> UserModel:
        self._session.add(user)
        await self._session.flush()
        return user

    async def add_refresh_token(self, token: RefreshTokenModel) -> RefreshTokenModel:
        self._session.add(token)
        await self._session.flush()
        return token

    async def get_refresh_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> RefreshTokenModel | None:
        stmt = select(RefreshTokenModel).where(RefreshTokenModel.token_hash == token_hash)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()

    async def revoke_refresh_token_family(
        self,
        family_id: UUID,
        *,
        revoked_at: datetime,
    ) -> None:
        stmt = (
            update(RefreshTokenModel)
            .where(
                RefreshTokenModel.family_id == family_id,
                RefreshTokenModel.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        await self._session.execute(stmt)

    async def revoke_all_user_refresh_tokens(
        self,
        user_id: UUID,
        *,
        revoked_at: datetime,
    ) -> None:
        stmt = (
            update(RefreshTokenModel)
            .where(
                RefreshTokenModel.user_id == user_id,
                RefreshTokenModel.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        await self._session.execute(stmt)

    async def add_password_reset_token(
        self,
        token: PasswordResetTokenModel,
    ) -> PasswordResetTokenModel:
        self._session.add(token)
        await self._session.flush()
        return token

    async def get_password_reset_token_by_hash(
        self,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> PasswordResetTokenModel | None:
        stmt = select(PasswordResetTokenModel).where(
            PasswordResetTokenModel.token_hash == token_hash
        )
        if for_update:
            stmt = stmt.with_for_update()
        return (await self._session.scalars(stmt)).first()
