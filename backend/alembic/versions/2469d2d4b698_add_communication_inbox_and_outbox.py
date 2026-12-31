"""add communication inbox and outbox

Revision ID: 2469d2d4b698
Revises: ace68eee8efa
Create Date: 2026-10-02 17:11:43.441141
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "2469d2d4b698"
down_revision: str | None = "ace68eee8efa"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"
NEW_TENANT_TABLES = (
    "client_communication_preferences",
    "communication_templates",
    "communication_threads",
    "communication_messages",
)


def upgrade() -> None:
    op.create_table(
        "client_communication_preferences",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("email_enabled", sa.Boolean(), nullable=False),
        sa.Column("sms_enabled", sa.Boolean(), nullable=False),
        sa.Column("marketing_email_opt_in", sa.Boolean(), nullable=False),
        sa.Column("marketing_sms_opt_in", sa.Boolean(), nullable=False),
        sa.Column("email_opted_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sms_opted_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by_user_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_client_communication_preferences_client",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["user_accounts.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "client_id", name="uq_client_communication_preferences_client"
        ),
    )
    op.create_index(
        op.f("ix_client_communication_preferences_client_id"),
        "client_communication_preferences",
        ["client_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_client_communication_preferences_organization_id"),
        "client_communication_preferences",
        ["organization_id"],
        unique=False,
    )
    op.create_table(
        "communication_templates",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("location_id", sa.String(length=64), nullable=True),
        sa.Column("key", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "channel",
            sa.Enum("EMAIL", "SMS", name="communication_template_channel"),
            nullable=False,
        ),
        sa.Column(
            "kind",
            sa.Enum(
                "MANUAL",
                "APPOINTMENT_CONFIRMATION",
                "APPOINTMENT_REMINDER",
                "APPOINTMENT_CANCELLATION",
                "INTAKE_REMINDER",
                "POST_VISIT",
                "CREDIT_ALERT",
                name="communication_template_kind",
            ),
            nullable=False,
        ),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("marketing", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_communication_templates_location",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "id", name="uq_communication_templates_organization_id"
        ),
    )
    op.create_index(
        "uq_communication_templates_global_key_channel",
        "communication_templates",
        ["organization_id", "key", "channel"],
        unique=True,
        postgresql_where=sa.text("location_id IS NULL"),
        sqlite_where=sa.text("location_id IS NULL"),
    )
    op.create_index(
        "uq_communication_templates_location_key_channel",
        "communication_templates",
        ["organization_id", "location_id", "key", "channel"],
        unique=True,
        postgresql_where=sa.text("location_id IS NOT NULL"),
        sqlite_where=sa.text("location_id IS NOT NULL"),
    )
    op.create_index(
        op.f("ix_communication_templates_location_id"),
        "communication_templates",
        ["location_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_templates_organization_id"),
        "communication_templates",
        ["organization_id"],
        unique=False,
    )
    op.create_table(
        "communication_threads",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("location_id", sa.String(length=64), nullable=False),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("closed", sa.Boolean(), nullable=False),
        sa.Column("unread_count", sa.Integer(), nullable=False),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_communication_threads_client",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_communication_threads_location",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "client_id",
            "location_id",
            name="uq_communication_threads_client_location",
        ),
        sa.UniqueConstraint(
            "organization_id", "id", name="uq_communication_threads_organization_id"
        ),
    )
    op.create_index(
        op.f("ix_communication_threads_client_id"),
        "communication_threads",
        ["client_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_threads_last_message_at"),
        "communication_threads",
        ["last_message_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_threads_location_id"),
        "communication_threads",
        ["location_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_threads_organization_id"),
        "communication_threads",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_communication_threads_queue",
        "communication_threads",
        ["organization_id", "location_id", "last_message_at"],
        unique=False,
    )
    op.create_table(
        "communication_messages",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=64), nullable=False),
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("appointment_id", sa.String(length=64), nullable=True),
        sa.Column("template_id", sa.String(length=64), nullable=True),
        sa.Column(
            "direction",
            sa.Enum("INBOUND", "OUTBOUND", name="communication_direction"),
            nullable=False,
        ),
        sa.Column(
            "channel", sa.Enum("EMAIL", "SMS", name="communication_message_channel"), nullable=False
        ),
        sa.Column(
            "kind",
            sa.Enum(
                "MANUAL",
                "APPOINTMENT_CONFIRMATION",
                "APPOINTMENT_REMINDER",
                "APPOINTMENT_CANCELLATION",
                "INTAKE_REMINDER",
                "POST_VISIT",
                "CREDIT_ALERT",
                name="communication_message_kind",
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "DRAFT",
                "QUEUED",
                "SENT",
                "DELIVERED",
                "FAILED",
                "CANCELED",
                name="communication_status",
            ),
            nullable=False,
        ),
        sa.Column("marketing", sa.Boolean(), nullable=False),
        sa.Column("subject", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("recipient", sa.String(length=320), nullable=False),
        sa.Column("automation_key", sa.String(length=240), nullable=True),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_message_id", sa.String(length=240), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["organization_id", "appointment_id"],
            ["appointments.organization_id", "appointments.id"],
            name="fk_communication_messages_appointment",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_communication_messages_client",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "template_id"],
            ["communication_templates.organization_id", "communication_templates.id"],
            name="fk_communication_messages_template",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "thread_id"],
            ["communication_threads.organization_id", "communication_threads.id"],
            name="fk_communication_messages_thread",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "automation_key", name="uq_communication_messages_automation_key"
        ),
    )
    op.create_index(
        op.f("ix_communication_messages_appointment_id"),
        "communication_messages",
        ["appointment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_messages_client_id"),
        "communication_messages",
        ["client_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_messages_organization_id"),
        "communication_messages",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_communication_messages_outbox",
        "communication_messages",
        ["organization_id", "status", "scheduled_for"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_messages_scheduled_for"),
        "communication_messages",
        ["scheduled_for"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_messages_template_id"),
        "communication_messages",
        ["template_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_communication_messages_thread_id"),
        "communication_messages",
        ["thread_id"],
        unique=False,
    )
    if op.get_bind().dialect.name == "postgresql":
        for table_name in NEW_TENANT_TABLES:
            op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
            op.execute(
                f"""
                CREATE POLICY {table_name}_tenant_isolation ON "{table_name}"
                USING (
                    organization_id = NULLIF(current_setting('{TENANT_SETTING}', true), '')
                )
                WITH CHECK (
                    organization_id = NULLIF(current_setting('{TENANT_SETTING}', true), '')
                )
                """
            )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table_name in reversed(NEW_TENANT_TABLES):
            op.execute(f"DROP POLICY IF EXISTS {table_name}_tenant_isolation ON {table_name}")
            op.execute(f'ALTER TABLE "{table_name}" DISABLE ROW LEVEL SECURITY')

    op.drop_index(op.f("ix_communication_messages_thread_id"), table_name="communication_messages")
    op.drop_index(
        op.f("ix_communication_messages_template_id"), table_name="communication_messages"
    )
    op.drop_index(
        op.f("ix_communication_messages_scheduled_for"), table_name="communication_messages"
    )
    op.drop_index("ix_communication_messages_outbox", table_name="communication_messages")
    op.drop_index(
        op.f("ix_communication_messages_organization_id"), table_name="communication_messages"
    )
    op.drop_index(op.f("ix_communication_messages_client_id"), table_name="communication_messages")
    op.drop_index(
        op.f("ix_communication_messages_appointment_id"), table_name="communication_messages"
    )
    op.drop_table("communication_messages")
    op.drop_index("ix_communication_threads_queue", table_name="communication_threads")
    op.drop_index(
        op.f("ix_communication_threads_organization_id"), table_name="communication_threads"
    )
    op.drop_index(op.f("ix_communication_threads_location_id"), table_name="communication_threads")
    op.drop_index(
        op.f("ix_communication_threads_last_message_at"), table_name="communication_threads"
    )
    op.drop_index(op.f("ix_communication_threads_client_id"), table_name="communication_threads")
    op.drop_table("communication_threads")
    op.drop_index(
        op.f("ix_communication_templates_organization_id"), table_name="communication_templates"
    )
    op.drop_index(
        "uq_communication_templates_location_key_channel",
        table_name="communication_templates",
    )
    op.drop_index(
        "uq_communication_templates_global_key_channel",
        table_name="communication_templates",
    )
    op.drop_index(
        op.f("ix_communication_templates_location_id"), table_name="communication_templates"
    )
    op.drop_table("communication_templates")
    op.drop_index(
        op.f("ix_client_communication_preferences_organization_id"),
        table_name="client_communication_preferences",
    )
    op.drop_index(
        op.f("ix_client_communication_preferences_client_id"),
        table_name="client_communication_preferences",
    )
    op.drop_table("client_communication_preferences")

    if op.get_bind().dialect.name == "postgresql":
        for enum_name in (
            "communication_status",
            "communication_message_kind",
            "communication_message_channel",
            "communication_direction",
            "communication_template_kind",
            "communication_template_channel",
        ):
            sa.Enum(name=enum_name).drop(op.get_bind(), checkfirst=True)
