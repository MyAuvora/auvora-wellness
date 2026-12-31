"""studio signup

Revision ID: f1b6d2c4a5e7
Revises: e9a5c1b3f4d6
Create Date: 2026-11-25 13:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f1b6d2c4a5e7"
down_revision: str | None = "e9a5c1b3f4d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organizations", sa.Column("created_by_clerk_user_id", sa.String(length=120), nullable=True)
    )
    op.create_index(
        "ix_organizations_created_by_clerk_user_id", "organizations", ["created_by_clerk_user_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_organizations_created_by_clerk_user_id", table_name="organizations")
    op.drop_column("organizations", "created_by_clerk_user_id")
