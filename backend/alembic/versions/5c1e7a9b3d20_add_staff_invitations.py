"""add staff invitations

Revision ID: 5c1e7a9b3d20
Revises: 2469d2d4b698
Create Date: 2026-10-24 23:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "5c1e7a9b3d20"
down_revision: str | None = "2469d2d4b698"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"


def upgrade() -> None:
    op.create_table(
        "staff_invitations",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("location_ids", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("clerk_invitation_id", sa.String(length=120), nullable=False),
        sa.Column("invited_by_user_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "email", name="uq_staff_invitations_email"),
    )
    op.create_index(
        op.f("ix_staff_invitations_organization_id"),
        "staff_invitations",
        ["organization_id"],
        unique=False,
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute('ALTER TABLE "staff_invitations" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "staff_invitations" FORCE ROW LEVEL SECURITY')
        op.execute(
            f"""
            CREATE POLICY staff_invitations_tenant_isolation ON "staff_invitations"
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
        op.execute("DROP POLICY IF EXISTS staff_invitations_tenant_isolation ON staff_invitations")
        op.execute('ALTER TABLE "staff_invitations" DISABLE ROW LEVEL SECURITY')
    op.drop_index(op.f("ix_staff_invitations_organization_id"), table_name="staff_invitations")
    op.drop_table("staff_invitations")
