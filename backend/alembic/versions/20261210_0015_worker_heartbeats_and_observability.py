"""Add worker_heartbeats table and pending outbox age index for observability.

Revision ID: 0015_worker_heartbeats_and_observability
Revises: 0014_media_cleanup_checkpoints
Create Date: 2026-12-10 14:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_worker_heartbeats_and_observability"
down_revision: str | None = "0014_media_cleanup_checkpoints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(length=100), nullable=False),
        sa.Column("worker_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("current_operation", sa.String(length=128), nullable=True),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_progress_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_operation", sa.String(length=128), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "consecutive_failures",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "processed_count",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "retry_count",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "failed_count",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("last_duration_ms", sa.Float(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('STARTING', 'RUNNING', 'DRAINING', 'STOPPED', 'ERROR')",
            name="status",
        ),
        sa.CheckConstraint("consecutive_failures >= 0", name="consecutive_failures"),
        sa.CheckConstraint("processed_count >= 0", name="processed_count"),
        sa.CheckConstraint("retry_count >= 0", name="retry_count"),
        sa.CheckConstraint("failed_count >= 0", name="failed_count"),
        sa.PrimaryKeyConstraint("worker_id"),
    )
    op.create_index(
        "ix_worker_heartbeats_type_heartbeat",
        "worker_heartbeats",
        ["worker_type", "last_heartbeat_at"],
        unique=False,
    )
    op.create_index(
        "ix_outbox_jobs_pending_created",
        "outbox_jobs",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("status = 'PENDING'"),
    )


def downgrade() -> None:
    op.drop_index("ix_outbox_jobs_pending_created", table_name="outbox_jobs")
    op.drop_index("ix_worker_heartbeats_type_heartbeat", table_name="worker_heartbeats")
    op.drop_table("worker_heartbeats")
