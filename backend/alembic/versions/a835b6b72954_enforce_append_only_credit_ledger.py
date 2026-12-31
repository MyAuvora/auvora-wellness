"""enforce append only credit ledger

Revision ID: a835b6b72954
Revises: 52282b719295
Create Date: 2026-09-10 23:58:41.912765
"""

from collections.abc import Sequence

from alembic import op

revision: str = "a835b6b72954"
down_revision: str | None = "52282b719295"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            """
            CREATE FUNCTION reject_credit_ledger_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'credit_ledger_entries is append-only'
                    USING ERRCODE = '55000';
            END;
            $$
            """
        )
        op.execute(
            """
            CREATE TRIGGER credit_ledger_entries_append_only
            BEFORE UPDATE OR DELETE ON credit_ledger_entries
            FOR EACH ROW EXECUTE FUNCTION reject_credit_ledger_mutation()
            """
        )
        return

    if op.get_bind().dialect.name == "sqlite":
        op.execute(
            """
            CREATE TRIGGER credit_ledger_entries_prevent_update
            BEFORE UPDATE ON credit_ledger_entries
            BEGIN
                SELECT RAISE(ABORT, 'credit_ledger_entries is append-only');
            END
            """
        )
        op.execute(
            """
            CREATE TRIGGER credit_ledger_entries_prevent_delete
            BEFORE DELETE ON credit_ledger_entries
            BEGIN
                SELECT RAISE(ABORT, 'credit_ledger_entries is append-only');
            END
            """
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "DROP TRIGGER IF EXISTS credit_ledger_entries_append_only ON credit_ledger_entries"
        )
        op.execute("DROP FUNCTION IF EXISTS reject_credit_ledger_mutation()")
        return

    if op.get_bind().dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS credit_ledger_entries_prevent_delete")
        op.execute("DROP TRIGGER IF EXISTS credit_ledger_entries_prevent_update")
