"""Add reconciliation_runs execution metadata, window uniqueness, and lifecycle statuses.

Revision ID: 0006_reconcile_metadata
Revises: 0005_delivery_attempts
Create Date: 2026-12-04 21:35:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_reconcile_metadata"
down_revision: str | None = "0005_delivery_attempts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "reconciliation_runs",
        sa.Column("locked_by", sa.String(100), nullable=True),
    )
    op.add_column(
        "reconciliation_runs",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "reconciliation_runs",
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "reconciliation_runs",
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "reconciliation_runs",
        sa.Column(
            "summary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "reconciliation_runs",
        sa.Column("error_message", sa.Text(), nullable=True),
    )
    op.drop_constraint(
        "status",
        "reconciliation_runs",
        type_="check",
    )
    op.create_check_constraint(
        "status",
        "reconciliation_runs",
        "status IN ('RUNNING', 'MATCHED', 'MISMATCH_FOUND', 'FAILED')",
    )
    op.create_unique_constraint(
        "uq_reconciliation_runs_period_window",
        "reconciliation_runs",
        ["period_start", "period_end"],
    )
    op.create_index(
        "ix_reconciliation_runs_period_start",
        "reconciliation_runs",
        ["period_start"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_reconciliation_runs_period_start", table_name="reconciliation_runs")
    op.drop_constraint(
        "uq_reconciliation_runs_period_window",
        "reconciliation_runs",
        type_="unique",
    )
    op.drop_constraint(
        "status",
        "reconciliation_runs",
        type_="check",
    )
    op.execute("DELETE FROM reconciliation_runs WHERE status IN ('RUNNING', 'FAILED')")
    op.create_check_constraint(
        "status",
        "reconciliation_runs",
        "status IN ('MATCHED', 'MISMATCH_FOUND')",
    )
    op.drop_column("reconciliation_runs", "error_message")
    op.drop_column("reconciliation_runs", "summary_json")
    op.drop_column("reconciliation_runs", "completed_at")
    op.drop_column("reconciliation_runs", "started_at")
    op.drop_column("reconciliation_runs", "lease_expires_at")
    op.drop_column("reconciliation_runs", "locked_by")
