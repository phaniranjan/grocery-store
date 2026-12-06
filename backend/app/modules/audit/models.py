import ipaddress
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, String, func, text
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.core.database import Base

_AUDIT_REQUEST_ID_MAX_LEN = 64


def normalize_ip_for_inet(value: str | None) -> str | None:
    """Validate and normalize an IPv4/IPv6 string for PostgreSQL INET storage."""
    if not value:
        return None
    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def truncate_request_id(value: str | None) -> str | None:
    """Bound request correlation IDs to the 64-character audit_logs column width."""
    if not value:
        return None
    return value[:_AUDIT_REQUEST_ID_MAX_LEN]


class AuditLogModel(Base):
    """Append-only audit trail entry mapped to the audit_logs table."""

    __tablename__ = "audit_logs"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
        server_default=text("gen_random_uuid()"),
    )
    actor_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        default=None,
    )
    actor_role: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True, default=None
    )
    before_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True, default=None)
    after_state: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True, default=None)
    ip_address: Mapped[str | None] = mapped_column(INET, nullable=True, default=None)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    @validates("ip_address")
    def _validate_ip_address(self, _key: str, value: str | None) -> str | None:
        return normalize_ip_for_inet(value)

    @validates("request_id")
    def _validate_request_id(self, _key: str, value: str | None) -> str | None:
        return truncate_request_id(value)
