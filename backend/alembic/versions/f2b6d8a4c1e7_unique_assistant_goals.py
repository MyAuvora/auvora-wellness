"""one assistant goal per metric and month

Revision ID: f2b6d8a4c1e7
Revises: e5c1a7d3b9f2
Create Date: 2026-11-19 18:30:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f2b6d8a4c1e7"
down_revision: str | None = "e5c1a7d3b9f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        # Forced RLS would hide every tenant's rows from this cleanup.
        op.execute('ALTER TABLE "assistant_memories" NO FORCE ROW LEVEL SECURITY')
        op.execute(
            """
            DELETE FROM assistant_memories newer
            USING assistant_memories older
            WHERE newer.kind = 'goal' AND older.kind = 'goal'
              AND newer.organization_id = older.organization_id
              AND newer.metric = older.metric AND newer.period = older.period
              AND (newer.created_at, newer.id) > (older.created_at, older.id)
            """
        )
        op.execute('ALTER TABLE "assistant_memories" FORCE ROW LEVEL SECURITY')
    op.create_unique_constraint(
        "uq_assistant_memories_goal",
        "assistant_memories",
        ["organization_id", "kind", "metric", "period"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_assistant_memories_goal", "assistant_memories", type_="unique")
