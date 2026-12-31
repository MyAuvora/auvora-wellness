"""add postal code and city to clients and leads

Revision ID: d4b8e2f6a1c9
Revises: c3a9e5f1b7d2
Create Date: 2026-11-19 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4b8e2f6a1c9"
down_revision: str | None = "c3a9e5f1b7d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("clients", "leads")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(
            table,
            sa.Column("postal_code", sa.String(length=20), nullable=False, server_default=""),
        )
        op.add_column(
            table, sa.Column("city", sa.String(length=120), nullable=False, server_default="")
        )
        op.create_index(f"ix_{table}_postal_code", table, ["postal_code"])


def downgrade() -> None:
    for table in TABLES:
        op.drop_index(f"ix_{table}_postal_code", table_name=table)
        op.drop_column(table, "city")
        op.drop_column(table, "postal_code")
