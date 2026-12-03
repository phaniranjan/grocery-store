from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLogModel


class AuditLogRepository(Protocol):
    """Persistence contract for append-only audit log records (never owns transactions)."""

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel: ...


class SqlAlchemyAuditLogRepository:
    """Async SQLAlchemy repository for append-only audit_logs rows."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add_entry(self, entry: AuditLogModel) -> AuditLogModel:
        self._session.add(entry)
        await self._session.flush()
        return entry
