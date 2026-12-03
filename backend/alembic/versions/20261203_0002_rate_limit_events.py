"""Add PostgreSQL rate_limit_events table for distributed sliding-window rate limiting.

Revision ID: 0002_rate_limit_events
Revises: 0001_initial_schema
Create Date: 2026-12-03 01:50:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_rate_limit_events"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rate_limit_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("bucket_key", sa.String(length=384), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_rate_limit_events"),
    )
    op.create_index(
        "ix_rate_limit_events_bucket_created",
        "rate_limit_events",
        ["bucket_key", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_rate_limit_events_created_at",
        "rate_limit_events",
        ["created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_rate_limit_events_created_at", table_name="rate_limit_events")
    op.drop_index("ix_rate_limit_events_bucket_created", table_name="rate_limit_events")
    op.drop_table("rate_limit_events")
