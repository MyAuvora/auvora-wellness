"""add resource operation tasks

Revision ID: ace68eee8efa
Revises: a7de54f6361f
Create Date: 2026-09-29 17:42:29.664588
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "ace68eee8efa"
down_revision: str | None = "a7de54f6361f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"
TABLE_NAME = "resource_operation_tasks"


def upgrade() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("location_id", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.String(length=64), nullable=False),
        sa.Column("appointment_id", sa.String(length=64), nullable=True),
        sa.Column(
            "task_type",
            sa.Enum(
                "TURNAROUND",
                "CLEANING",
                "SANITATION",
                "CHEMISTRY",
                "INSPECTION",
                "MAINTENANCE",
                "REPAIR",
                name="resource_task_type",
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(
                "OPEN",
                "IN_PROGRESS",
                "COMPLETED",
                "CANCELED",
                name="resource_task_status",
            ),
            nullable=False,
        ),
        sa.Column(
            "priority",
            sa.Enum("ROUTINE", "HIGH", "CRITICAL", name="resource_task_priority"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("blocks_booking", sa.Boolean(), nullable=False),
        sa.Column("measurement_label", sa.String(length=120), nullable=False),
        sa.Column("measurement_unit", sa.String(length=40), nullable=False),
        sa.Column("acceptable_min", sa.Float(), nullable=True),
        sa.Column("acceptable_max", sa.Float(), nullable=True),
        sa.Column("measurement_value", sa.Float(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completion_notes", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=64), nullable=True),
        sa.Column("completed_by_user_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "acceptable_min IS NULL OR acceptable_max IS NULL OR acceptable_min <= acceptable_max",
            name="ck_resource_tasks_acceptable_range",
        ),
        sa.ForeignKeyConstraint(
            ["completed_by_user_id"], ["user_accounts.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["user_accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["organization_id", "appointment_id"],
            ["appointments.organization_id", "appointments.id"],
            name="fk_resource_tasks_appointment",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_resource_tasks_location",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "resource_id"],
            ["resources.organization_id", "resources.id"],
            name="fk_resource_tasks_resource",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "appointment_id",
            "resource_id",
            "task_type",
            name="uq_resource_tasks_appointment_type",
        ),
    )
    op.create_index(
        op.f("ix_resource_operation_tasks_appointment_id"),
        TABLE_NAME,
        ["appointment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_resource_operation_tasks_due_at"), TABLE_NAME, ["due_at"], unique=False
    )
    op.create_index(
        op.f("ix_resource_operation_tasks_location_id"),
        TABLE_NAME,
        ["location_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_resource_operation_tasks_organization_id"),
        TABLE_NAME,
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_resource_operation_tasks_resource_id"),
        TABLE_NAME,
        ["resource_id"],
        unique=False,
    )
    op.create_index(
        "ix_resource_tasks_queue",
        TABLE_NAME,
        ["organization_id", "status", "due_at"],
        unique=False,
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(f'ALTER TABLE "{TABLE_NAME}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{TABLE_NAME}" FORCE ROW LEVEL SECURITY')
        op.execute(
            f"""
            CREATE POLICY {TABLE_NAME}_tenant_isolation ON "{TABLE_NAME}"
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
        op.execute(f"DROP POLICY IF EXISTS {TABLE_NAME}_tenant_isolation ON {TABLE_NAME}")
        op.execute(f'ALTER TABLE "{TABLE_NAME}" DISABLE ROW LEVEL SECURITY')

    op.drop_index("ix_resource_tasks_queue", table_name=TABLE_NAME)
    op.drop_index(op.f("ix_resource_operation_tasks_resource_id"), table_name=TABLE_NAME)
    op.drop_index(op.f("ix_resource_operation_tasks_organization_id"), table_name=TABLE_NAME)
    op.drop_index(op.f("ix_resource_operation_tasks_location_id"), table_name=TABLE_NAME)
    op.drop_index(op.f("ix_resource_operation_tasks_due_at"), table_name=TABLE_NAME)
    op.drop_index(op.f("ix_resource_operation_tasks_appointment_id"), table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)

    if op.get_bind().dialect.name == "postgresql":
        for enum_name in (
            "resource_task_priority",
            "resource_task_status",
            "resource_task_type",
        ):
            sa.Enum(name=enum_name).drop(op.get_bind(), checkfirst=True)
