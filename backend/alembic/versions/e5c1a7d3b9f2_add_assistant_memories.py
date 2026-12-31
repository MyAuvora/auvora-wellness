"""add assistant memories (goals and notes)

Revision ID: e5c1a7d3b9f2
Revises: d4b8e2f6a1c9
Create Date: 2026-11-19 18:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5c1a7d3b9f2"
down_revision: str | None = "d4b8e2f6a1c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"
TABLE_NAME = "assistant_memories"


def upgrade() -> None:
    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=True),
        sa.Column("metric", sa.String(length=40), nullable=True),
        sa.Column("period", sa.String(length=7), nullable=True),
        sa.Column("target", sa.Float(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_assistant_memories_organization_id"), TABLE_NAME, ["organization_id"])
    op.create_index("ix_assistant_memories_kind", TABLE_NAME, ["organization_id", "kind"])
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
        op.execute(f'DROP POLICY IF EXISTS {TABLE_NAME}_tenant_isolation ON "{TABLE_NAME}"')
        op.execute(f'ALTER TABLE "{TABLE_NAME}" DISABLE ROW LEVEL SECURITY')
    op.drop_index("ix_assistant_memories_kind", table_name=TABLE_NAME)
    op.drop_index(op.f("ix_assistant_memories_organization_id"), table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)
