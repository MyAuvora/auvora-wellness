"""purchase agreement form kind

Revision ID: d8f4b0a2e3c5
Revises: c7e3a9f1d2b4
Create Date: 2026-11-20 16:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d8f4b0a2e3c5"
down_revision: str | None = "c7e3a9f1d2b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE form_kind ADD VALUE IF NOT EXISTS 'PURCHASE_AGREEMENT'")


def downgrade() -> None:
    """Postgres cannot drop an enum value; the unused value is harmless."""
