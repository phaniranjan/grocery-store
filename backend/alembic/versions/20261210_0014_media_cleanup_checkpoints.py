"""Add persistent media cleanup scan checkpoints and keyset pagination index.

Revision ID: 0014_media_cleanup_checkpoints
Revises: 0013_catalogue_enrichment
Create Date: 2026-12-10 12:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014_media_cleanup_checkpoints"
down_revision: str | None = "0013_catalogue_enrichment"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "catalogue_media_scan_checkpoints",
        sa.Column("scan_name", sa.String(length=64), nullable=False),
        sa.Column("scope_key", sa.String(length=512), nullable=False),
        sa.Column("cursor_after_key", sa.String(length=512), nullable=True),
        sa.Column("cursor_created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cursor_asset_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "scan_name IN ('orphan_media', 'missing_media')",
            name="ck_catalogue_media_scan_checkpoints_scan_name",
        ),
        sa.PrimaryKeyConstraint("scan_name"),
    )
    op.create_index(
        "ix_catalogue_media_assets_created_id",
        "catalogue_media_assets",
        ["created_at", "id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_catalogue_media_assets_created_id", table_name="catalogue_media_assets")
    op.drop_table("catalogue_media_scan_checkpoints")
