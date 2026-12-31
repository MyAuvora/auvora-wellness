"""add stripe connect account to organizations

Revision ID: c3a9e5f1b7d2
Revises: 8d4f2b6e1a73
Create Date: 2026-10-24 19:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3a9e5f1b7d2"
down_revision: str | None = "8d4f2b6e1a73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "organizations", sa.Column("stripe_account_id", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "organizations",
        sa.Column(
            "stripe_charges_enabled", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_unique_constraint(
        "uq_organizations_stripe_account_id", "organizations", ["stripe_account_id"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_organizations_stripe_account_id", "organizations", type_="unique")
    op.drop_column("organizations", "stripe_charges_enabled")
    op.drop_column("organizations", "stripe_account_id")
