"""add leads

Revision ID: 8d4f2b6e1a73
Revises: 5c1e7a9b3d20
Create Date: 2026-10-25 00:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "8d4f2b6e1a73"
down_revision: str | None = "5c1e7a9b3d20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"


def upgrade() -> None:
    op.create_table(
        "leads",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("first_name", sa.String(length=120), nullable=False),
        sa.Column("last_name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("phone", sa.String(length=40), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("interest", sa.String(length=200), nullable=False),
        sa.Column("location_id", sa.String(length=64), nullable=True),
        sa.Column("stage", sa.String(length=32), nullable=False),
        sa.Column("next_follow_up_on", sa.Date(), nullable=True),
        sa.Column("last_contacted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("converted_client_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_leads_organization_id"), "leads", ["organization_id"], unique=False)
    op.create_index("ix_leads_organization_stage", "leads", ["organization_id", "stage"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute('ALTER TABLE "leads" ENABLE ROW LEVEL SECURITY')
        op.execute('ALTER TABLE "leads" FORCE ROW LEVEL SECURITY')
        op.execute(
            f"""
            CREATE POLICY leads_tenant_isolation ON "leads"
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
        op.execute("DROP POLICY IF EXISTS leads_tenant_isolation ON leads")
        op.execute('ALTER TABLE "leads" DISABLE ROW LEVEL SECURITY')
    op.drop_index("ix_leads_organization_stage", table_name="leads")
    op.drop_index(op.f("ix_leads_organization_id"), table_name="leads")
    op.drop_table("leads")
