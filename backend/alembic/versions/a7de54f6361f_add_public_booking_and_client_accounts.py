"""add public booking and client accounts

Revision ID: a7de54f6361f
Revises: ee07bf03a593
Create Date: 2026-09-15 16:51:38.659541
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7de54f6361f"
down_revision: str | None = "ee07bf03a593"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"
TABLE_NAME = "client_accounts"


def upgrade() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_client_accounts_client",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user_accounts.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "client_id", name="uq_client_accounts_client"),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_client_accounts_user"),
    )
    op.create_index(op.f("ix_client_accounts_client_id"), TABLE_NAME, ["client_id"], unique=False)
    op.create_index(
        op.f("ix_client_accounts_organization_id"),
        TABLE_NAME,
        ["organization_id"],
        unique=False,
    )
    op.create_index(op.f("ix_client_accounts_user_id"), TABLE_NAME, ["user_id"], unique=False)

    with op.batch_alter_table("appointments") as batch_op:
        batch_op.add_column(sa.Column("booking_idempotency_key", sa.String(length=120)))
        batch_op.create_index(
            "ix_appointments_booking_idempotency_key",
            ["booking_idempotency_key"],
            unique=False,
        )
        batch_op.create_unique_constraint(
            "uq_appointments_booking_idempotency",
            ["organization_id", "booking_idempotency_key"],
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

    with op.batch_alter_table("appointments") as batch_op:
        batch_op.drop_constraint("uq_appointments_booking_idempotency", type_="unique")
        batch_op.drop_index("ix_appointments_booking_idempotency_key")
        batch_op.drop_column("booking_idempotency_key")

    op.drop_index(op.f("ix_client_accounts_user_id"), table_name=TABLE_NAME)
    op.drop_index(op.f("ix_client_accounts_organization_id"), table_name=TABLE_NAME)
    op.drop_index(op.f("ix_client_accounts_client_id"), table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)
