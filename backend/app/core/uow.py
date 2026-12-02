from types import TracebackType
from typing import Protocol, Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class UnitOfWork(Protocol):
    """Transaction boundary owned by domain services; repositories must never commit."""

    @property
    def session(self) -> AsyncSession: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...


class SqlAlchemyUnitOfWork:
    """Single-use async SQLAlchemy UnitOfWork owning one atomic transaction."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None
        self._committed = False
        self._exhausted = False

    @property
    def session(self) -> AsyncSession:
        """Return the active AsyncSession; raises if outside context or already committed."""
        if self._session is None:
            raise RuntimeError("No active UnitOfWork context. Use 'async with uow:'.")
        if self._committed:
            raise RuntimeError("UnitOfWork transaction has already been committed.")
        return self._session

    async def __aenter__(self) -> Self:
        if self._exhausted:
            raise RuntimeError("UnitOfWork cannot be reused after completion.")
        if self._session is not None:
            raise RuntimeError("UnitOfWork context is already active.")
        self._session = self._session_factory()
        self._committed = False
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        session = self._session
        if session is None:
            return
        try:
            if exc_type is not None or not self._committed:
                await session.rollback()
        finally:
            try:
                await session.close()
            finally:
                self._session = None
                self._exhausted = True

    async def commit(self) -> None:
        """Commit all repository changes once within this transaction boundary."""
        if self._session is None:
            raise RuntimeError("No active UnitOfWork context. Use 'async with uow:'.")
        if self._committed:
            raise RuntimeError("UnitOfWork has already been committed.")
        await self._session.commit()
        self._committed = True

    async def rollback(self) -> None:
        """Roll back pending changes before transaction completion."""
        if self._session is None:
            raise RuntimeError("No active UnitOfWork context. Use 'async with uow:'.")
        if self._committed:
            raise RuntimeError("UnitOfWork has already been committed.")
        await self._session.rollback()
