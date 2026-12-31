"""appointment staff

Revision ID: b4d8f2a6c9e1
Revises: f2b6d8a4c1e7
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b4d8f2a6c9e1"
down_revision: str | None = "f2b6d8a4c1e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("appointments", sa.Column("staff_user_id", sa.String(length=64), nullable=True))
    op.create_foreign_key(
        "fk_appointments_staff_user", "appointments", "user_accounts", ["staff_user_id"], ["id"]
    )
    op.create_index("ix_appointments_staff_user_id", "appointments", ["staff_user_id"])


def downgrade() -> None:
    op.drop_index("ix_appointments_staff_user_id", table_name="appointments")
    op.drop_constraint("fk_appointments_staff_user", "appointments", type_="foreignkey")
    op.drop_column("appointments", "staff_user_id")
