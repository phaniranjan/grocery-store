from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.notifications.models import OutboxJobModel


class OutboxRepository(Protocol):
    """Persistence contract for transactional outbox jobs (never owns transactions)."""

    async def add_job(self, job: OutboxJobModel) -> OutboxJobModel: ...


class SqlAlchemyOutboxRepository:
    """Async SQLAlchemy repository for enqueueing transactional outbox jobs."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_job(self, job: OutboxJobModel) -> OutboxJobModel:
        self._session.add(job)
        await self._session.flush()
        return job
