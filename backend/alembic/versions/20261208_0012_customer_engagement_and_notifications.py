"""Add customer notification preferences, consent history, and notification logs.

Revision ID: 0012_customer_engagement
Revises: 0011_loyalty_and_rewards
Create Date: 2026-12-08 09:10:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_customer_engagement"
down_revision: str | None = "0011_loyalty_and_rewards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "customer_notification_preferences",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "transactional_email_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "marketing_email_consent",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("marketing_consent_granted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("marketing_consent_withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("marketing_consent_source", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name=op.f("fk_customer_notification_preferences_customer_id_customer_profiles"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_notification_preferences")),
        sa.UniqueConstraint("customer_id", name="uq_customer_notification_preferences_customer_id"),
    )

    # Backfill preferences for pre-0012 profiles without fabricating historical consent grant
    # timestamps (unknown legacy grant times remain NULL with explicit LEGACY_PROFILE source, and
    # no synthetic marketing_consent_history rows are fabricated).
    op.execute(
        """
        INSERT INTO customer_notification_preferences (
            id,
            customer_id,
            transactional_email_enabled,
            marketing_email_consent,
            marketing_consent_granted_at,
            marketing_consent_withdrawn_at,
            marketing_consent_source,
            created_at,
            updated_at
        )
        SELECT
            gen_random_uuid(),
            cp.id,
            TRUE,
            cp.marketing_opt_in,
            NULL,
            NULL,
            CASE WHEN cp.marketing_opt_in THEN 'LEGACY_PROFILE' ELSE NULL END,
            cp.created_at,
            cp.updated_at
        FROM customer_profiles cp
        ON CONFLICT (customer_id) DO NOTHING;
        """
    )

    op.create_table(
        "marketing_consent_history",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("consent_granted", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("ip_address", postgresql.INET(), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_marketing_consent_history_actor_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name=op.f("fk_marketing_consent_history_customer_id_customer_profiles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_marketing_consent_history")),
    )
    op.create_index(
        "ix_marketing_consent_history_customer_recorded",
        "marketing_consent_history",
        ["customer_id", sa.text("recorded_at DESC")],
        unique=False,
    )

    op.execute(
        """
        CREATE FUNCTION prevent_marketing_consent_history_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            -- Preserve immutable consent evidence while allowing GDPR erasure of IP/actor
            -- metadata solely after the owning customer profile has been anonymized.
            IF TG_OP = 'UPDATE'
               AND NEW.id = OLD.id
               AND NEW.customer_id = OLD.customer_id
               AND NEW.consent_granted = OLD.consent_granted
               AND NEW.source = OLD.source
               AND NEW.recorded_at = OLD.recorded_at
               AND NEW.ip_address IS NULL
               AND NEW.actor_user_id IS NULL
               AND NEW.request_id IS NULL
               AND EXISTS (
                   SELECT 1
                   FROM customer_profiles cp
                   WHERE cp.id = OLD.customer_id
                     AND cp.anonymized_at IS NOT NULL
               )
            THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'marketing_consent_history is append-only; % is prohibited', TG_OP;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_marketing_consent_history_immutable
        BEFORE UPDATE OR DELETE ON marketing_consent_history
        FOR EACH ROW
        EXECUTE FUNCTION prevent_marketing_consent_history_mutation();
        """
    )

    op.create_table(
        "notifications",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("outbox_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("category", sa.String(length=24), nullable=False),
        sa.Column(
            "channel",
            sa.String(length=16),
            server_default=sa.text("'EMAIL'"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("order_number", sa.String(length=64), nullable=True),
        sa.Column("recipient_domain", sa.String(length=120), nullable=True),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column("skip_reason", sa.String(length=64), nullable=True),
        sa.Column(
            "attempts",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "category IN ('TRANSACTIONAL', 'MARKETING')",
            name=op.f("ck_notifications_category"),
        ),
        sa.CheckConstraint(
            "channel IN ('EMAIL')",
            name=op.f("ck_notifications_channel"),
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'SENT', 'FAILED', 'DEAD_LETTER', 'SKIPPED')",
            name=op.f("ck_notifications_status"),
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name=op.f("ck_notifications_attempts"),
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["customer_profiles.id"],
            name=op.f("fk_notifications_customer_id_customer_profiles"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_notifications_order_id_orders"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["outbox_job_id"],
            ["outbox_jobs.id"],
            name=op.f("fk_notifications_outbox_job_id_outbox_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_notifications_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
        sa.UniqueConstraint("idempotency_key", name="uq_notifications_idempotency_key"),
    )
    op.create_index(
        "ix_notifications_customer_created",
        "notifications",
        ["customer_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_notifications_status_created",
        "notifications",
        ["status", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index("ix_notifications_order_id", "notifications", ["order_id"], unique=False)
    op.create_index(
        "ix_notifications_outbox_job_id", "notifications", ["outbox_job_id"], unique=False
    )

    op.create_table(
        "notification_delivery_attempts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("notification_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("outbox_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("provider_name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "attempted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "attempt_number > 0",
            name=op.f("ck_notification_delivery_attempts_number"),
        ),
        sa.CheckConstraint(
            "status IN ('SUCCEEDED', 'FAILED', 'SKIPPED')",
            name=op.f("ck_notification_delivery_attempts_status"),
        ),
        sa.ForeignKeyConstraint(
            ["notification_id"],
            ["notifications.id"],
            name=op.f("fk_notification_delivery_attempts_notification_id_notifications"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["outbox_job_id"],
            ["outbox_jobs.id"],
            name=op.f("fk_notification_delivery_attempts_outbox_job_id_outbox_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_delivery_attempts")),
    )
    op.create_index(
        "ix_notification_delivery_attempts_notif_attempt",
        "notification_delivery_attempts",
        ["notification_id", "attempt_number"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_notification_delivery_attempts_notif_attempt",
        table_name="notification_delivery_attempts",
    )
    op.drop_table("notification_delivery_attempts")

    op.drop_index("ix_notifications_outbox_job_id", table_name="notifications")
    op.drop_index("ix_notifications_order_id", table_name="notifications")
    op.drop_index("ix_notifications_status_created", table_name="notifications")
    op.drop_index("ix_notifications_customer_created", table_name="notifications")
    op.drop_table("notifications")

    op.execute(
        "DROP TRIGGER IF EXISTS trg_marketing_consent_history_immutable "
        "ON marketing_consent_history;"
    )
    op.execute("DROP FUNCTION IF EXISTS prevent_marketing_consent_history_mutation();")
    op.drop_index(
        "ix_marketing_consent_history_customer_recorded",
        table_name="marketing_consent_history",
    )
    op.drop_table("marketing_consent_history")

    op.drop_table("customer_notification_preferences")
