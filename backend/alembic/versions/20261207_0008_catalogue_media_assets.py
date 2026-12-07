"""Add catalogue_media_assets table and products.image_media_id FK.

Revision ID: 0008_catalogue_media_assets
Revises: 0007_local_sim_intents
Create Date: 2026-12-07 05:30:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_catalogue_media_assets"
down_revision: str | None = "0007_local_sim_intents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "catalogue_media_assets",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("storage_provider", sa.String(length=32), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column("content_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=False),
        sa.Column("public_url", sa.Text(), nullable=False),
        sa.Column("uploaded_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("size_bytes > 0", name="ck_catalogue_media_assets_size_bytes"),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name="fk_catalogue_media_assets_product_id_products",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by_user_id"],
            ["users.id"],
            name="fk_catalogue_media_assets_uploaded_by_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_catalogue_media_assets"),
        sa.UniqueConstraint("storage_key", name="uq_catalogue_media_assets_storage_key"),
    )
    op.create_index(
        "ix_catalogue_media_assets_product_id",
        "catalogue_media_assets",
        ["product_id"],
        unique=False,
    )

    op.add_column(
        "products",
        sa.Column("image_media_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_products_image_media_id_catalogue_media_assets",
        "products",
        "catalogue_media_assets",
        ["image_media_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_products_image_media_id_catalogue_media_assets",
        "products",
        type_="foreignkey",
    )
    op.drop_column("products", "image_media_id")
    op.drop_index("ix_catalogue_media_assets_product_id", table_name="catalogue_media_assets")
    op.drop_table("catalogue_media_assets")
