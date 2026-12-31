"""add invoices payments and refunds

Revision ID: ee07bf03a593
Revises: a835b6b72954
Create Date: 2026-09-11 00:23:59.441599
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "ee07bf03a593"
down_revision: str | None = "a835b6b72954"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"
NEW_TENANT_TABLES = (
    "invoices",
    "invoice_lines",
    "payments",
    "refunds",
    "financial_events",
)
IMMUTABLE_TABLES = ("invoice_lines", "financial_events")
DELETE_PROTECTED_TABLES = ("invoices", "payments", "refunds")


def enable_postgresql_rls() -> None:
    for table_name in NEW_TENANT_TABLES:
        op.execute(f'ALTER TABLE "{table_name}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table_name}" FORCE ROW LEVEL SECURITY')
        op.execute(
            f"""
            CREATE POLICY {table_name}_tenant_isolation ON "{table_name}"
            USING (
                organization_id = NULLIF(current_setting('{TENANT_SETTING}', true), '')
            )
            WITH CHECK (
                organization_id = NULLIF(current_setting('{TENANT_SETTING}', true), '')
            )
            """
        )


def install_history_protections() -> None:
    dialect_name = op.get_bind().dialect.name
    if dialect_name == "postgresql":
        op.execute(
            """
            CREATE FUNCTION reject_financial_history_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
                    USING ERRCODE = '55000';
            END;
            $$
            """
        )
        op.execute(
            """
            CREATE FUNCTION reject_financial_record_delete()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION '% cannot be deleted', TG_TABLE_NAME
                    USING ERRCODE = '55000';
            END;
            $$
            """
        )
        for table_name in IMMUTABLE_TABLES:
            op.execute(
                f"""
                CREATE TRIGGER {table_name}_append_only
                BEFORE UPDATE OR DELETE ON {table_name}
                FOR EACH ROW EXECUTE FUNCTION reject_financial_history_mutation()
                """
            )
        for table_name in DELETE_PROTECTED_TABLES:
            op.execute(
                f"""
                CREATE TRIGGER {table_name}_prevent_delete
                BEFORE DELETE ON {table_name}
                FOR EACH ROW EXECUTE FUNCTION reject_financial_record_delete()
                """
            )
        return

    if dialect_name == "sqlite":
        for table_name in IMMUTABLE_TABLES:
            op.execute(
                f"""
                CREATE TRIGGER {table_name}_prevent_update
                BEFORE UPDATE ON {table_name}
                BEGIN
                    SELECT RAISE(ABORT, '{table_name} is append-only');
                END
                """
            )
            op.execute(
                f"""
                CREATE TRIGGER {table_name}_prevent_delete
                BEFORE DELETE ON {table_name}
                BEGIN
                    SELECT RAISE(ABORT, '{table_name} is append-only');
                END
                """
            )
        for table_name in DELETE_PROTECTED_TABLES:
            op.execute(
                f"""
                CREATE TRIGGER {table_name}_prevent_delete
                BEFORE DELETE ON {table_name}
                BEGIN
                    SELECT RAISE(ABORT, '{table_name} cannot be deleted');
                END
                """
            )


def remove_history_protections() -> None:
    dialect_name = op.get_bind().dialect.name
    if dialect_name == "postgresql":
        for table_name in DELETE_PROTECTED_TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS {table_name}_prevent_delete ON {table_name}")
        for table_name in IMMUTABLE_TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS {table_name}_append_only ON {table_name}")
        op.execute("DROP FUNCTION IF EXISTS reject_financial_record_delete()")
        op.execute("DROP FUNCTION IF EXISTS reject_financial_history_mutation()")
        return

    if dialect_name == "sqlite":
        for table_name in DELETE_PROTECTED_TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS {table_name}_prevent_delete")
        for table_name in IMMUTABLE_TABLES:
            op.execute(f"DROP TRIGGER IF EXISTS {table_name}_prevent_delete")
            op.execute(f"DROP TRIGGER IF EXISTS {table_name}_prevent_update")


def disable_postgresql_rls() -> None:
    for table_name in reversed(NEW_TENANT_TABLES):
        op.execute(f'DROP POLICY IF EXISTS {table_name}_tenant_isolation ON "{table_name}"')
        op.execute(f'ALTER TABLE "{table_name}" NO FORCE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table_name}" DISABLE ROW LEVEL SECURITY')


def upgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    with op.batch_alter_table("clients") as batch_op:
        batch_op.add_column(sa.Column("stripe_customer_id", sa.String(length=200), nullable=True))
        batch_op.create_index("ix_clients_stripe_customer_id", ["stripe_customer_id"], unique=False)
        batch_op.create_unique_constraint(
            "uq_clients_stripe_customer", ["organization_id", "stripe_customer_id"]
        )

    op.create_table(
        "invoices",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("number", sa.String(length=40), nullable=False),
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("location_id", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "OPEN",
                "PAID",
                "PAYMENT_FAILED",
                "VOID",
                "PARTIALLY_REFUNDED",
                "REFUNDED",
                name="invoice_status",
            ),
            nullable=False,
        ),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("subtotal_cents", sa.Integer(), nullable=False),
        sa.Column("tax_cents", sa.Integer(), nullable=False),
        sa.Column("total_cents", sa.Integer(), nullable=False),
        sa.Column("amount_paid_cents", sa.Integer(), nullable=False),
        sa.Column("amount_refunded_cents", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "amount_paid_cents <= total_cents", name="ck_invoices_paid_not_excessive"
        ),
        sa.CheckConstraint("amount_paid_cents >= 0", name="ck_invoices_paid_non_negative"),
        sa.CheckConstraint(
            "amount_refunded_cents <= amount_paid_cents", name="ck_invoices_refunded_not_excessive"
        ),
        sa.CheckConstraint("amount_refunded_cents >= 0", name="ck_invoices_refunded_non_negative"),
        sa.CheckConstraint("subtotal_cents >= 0", name="ck_invoices_subtotal_non_negative"),
        sa.CheckConstraint("tax_cents >= 0", name="ck_invoices_tax_non_negative"),
        sa.CheckConstraint(
            "total_cents = subtotal_cents + tax_cents", name="ck_invoices_total_matches"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "client_id"],
            ["clients.organization_id", "clients.id"],
            name="fk_invoices_client",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "location_id"],
            ["locations.organization_id", "locations.id"],
            name="fk_invoices_location",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_invoices_organization_id"),
        sa.UniqueConstraint("organization_id", "idempotency_key", name="uq_invoices_idempotency"),
        sa.UniqueConstraint("organization_id", "number", name="uq_invoices_number"),
    )
    op.create_index(
        "ix_invoices_client_created",
        "invoices",
        ["organization_id", "client_id", "created_at"],
        unique=False,
    )
    op.create_index(op.f("ix_invoices_client_id"), "invoices", ["client_id"], unique=False)
    op.create_index(op.f("ix_invoices_location_id"), "invoices", ["location_id"], unique=False)
    op.create_index(
        op.f("ix_invoices_organization_id"), "invoices", ["organization_id"], unique=False
    )
    op.create_index(
        "ix_invoices_status_created",
        "invoices",
        ["organization_id", "status", "created_at"],
        unique=False,
    )
    op.create_table(
        "invoice_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), nullable=False),
        sa.Column(
            "item_type", sa.Enum("MEMBERSHIP", "PACKAGE", name="invoice_item_type"), nullable=False
        ),
        sa.Column("membership_plan_id", sa.String(length=64), nullable=True),
        sa.Column("package_offer_id", sa.String(length=64), nullable=True),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("modality_id", sa.String(length=64), nullable=True),
        sa.Column("included_credits", sa.Integer(), nullable=False),
        sa.Column("billing_interval", sa.String(length=20), nullable=True),
        sa.Column("valid_for_days", sa.Integer(), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_amount_cents", sa.Integer(), nullable=False),
        sa.Column("line_total_cents", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "(item_type = 'MEMBERSHIP' AND membership_plan_id IS NOT NULL AND package_offer_id IS NULL AND billing_interval IS NOT NULL AND valid_for_days IS NULL) OR (item_type = 'PACKAGE' AND package_offer_id IS NOT NULL AND membership_plan_id IS NULL AND billing_interval IS NULL AND valid_for_days IS NOT NULL AND included_credits > 0)",
            name="ck_invoice_lines_offer_matches_type",
        ),
        sa.CheckConstraint("included_credits >= 0", name="ck_invoice_lines_credits_non_negative"),
        sa.CheckConstraint(
            "line_total_cents = quantity * unit_amount_cents", name="ck_invoice_lines_total_matches"
        ),
        sa.CheckConstraint("quantity > 0", name="ck_invoice_lines_quantity_positive"),
        sa.CheckConstraint("unit_amount_cents >= 0", name="ck_invoice_lines_unit_non_negative"),
        sa.ForeignKeyConstraint(
            ["organization_id", "invoice_id"],
            ["invoices.organization_id", "invoices.id"],
            name="fk_invoice_lines_invoice",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "membership_plan_id"],
            ["membership_plans.organization_id", "membership_plans.id"],
            name="fk_invoice_lines_membership_plan",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "package_offer_id"],
            ["package_offers.organization_id", "package_offers.id"],
            name="fk_invoice_lines_package_offer",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_invoice_lines_organization_id"),
    )
    op.create_index(
        "ix_invoice_lines_invoice", "invoice_lines", ["organization_id", "invoice_id"], unique=False
    )
    op.create_index(
        op.f("ix_invoice_lines_invoice_id"), "invoice_lines", ["invoice_id"], unique=False
    )
    op.create_index(
        op.f("ix_invoice_lines_membership_plan_id"),
        "invoice_lines",
        ["membership_plan_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_invoice_lines_organization_id"), "invoice_lines", ["organization_id"], unique=False
    )
    op.create_index(
        op.f("ix_invoice_lines_package_offer_id"),
        "invoice_lines",
        ["package_offer_id"],
        unique=False,
    )
    op.create_table(
        "payments",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), nullable=False),
        sa.Column(
            "provider",
            sa.Enum("STRIPE", "CASH", "EXTERNAL", name="payment_provider"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum("PENDING", "SUCCEEDED", "FAILED", "CANCELED", name="payment_status"),
            nullable=False,
        ),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("provider_payment_id", sa.String(length=200), nullable=True),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("failure_message", sa.Text(), nullable=False),
        sa.Column("actor_user_id", sa.String(length=64), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint("amount_cents > 0", name="ck_payments_amount_positive"),
        sa.ForeignKeyConstraint(
            ["organization_id", "invoice_id"],
            ["invoices.organization_id", "invoices.id"],
            name="fk_payments_invoice",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_payments_organization_id"),
        sa.UniqueConstraint("organization_id", "idempotency_key", name="uq_payments_idempotency"),
        sa.UniqueConstraint(
            "organization_id", "provider_payment_id", name="uq_payments_provider_payment"
        ),
    )
    op.create_index(
        "ix_payments_invoice_created",
        "payments",
        ["organization_id", "invoice_id", "created_at"],
        unique=False,
    )
    op.create_index(op.f("ix_payments_invoice_id"), "payments", ["invoice_id"], unique=False)
    op.create_index(
        op.f("ix_payments_organization_id"), "payments", ["organization_id"], unique=False
    )
    op.create_index(
        op.f("ix_payments_provider_payment_id"), "payments", ["provider_payment_id"], unique=False
    )
    op.create_table(
        "refunds",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), nullable=False),
        sa.Column("payment_id", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.Enum("PENDING", "SUCCEEDED", "FAILED", name="refund_status"),
            nullable=False,
        ),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("provider_refund_id", sa.String(length=200), nullable=True),
        sa.Column("idempotency_key", sa.String(length=160), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("failure_message", sa.Text(), nullable=False),
        sa.Column("actor_user_id", sa.String(length=64), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint("amount_cents > 0", name="ck_refunds_amount_positive"),
        sa.ForeignKeyConstraint(
            ["organization_id", "invoice_id"],
            ["invoices.organization_id", "invoices.id"],
            name="fk_refunds_invoice",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "payment_id"],
            ["payments.organization_id", "payments.id"],
            name="fk_refunds_payment",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_refunds_organization_id"),
        sa.UniqueConstraint("organization_id", "idempotency_key", name="uq_refunds_idempotency"),
        sa.UniqueConstraint(
            "organization_id", "provider_refund_id", name="uq_refunds_provider_refund"
        ),
    )
    op.create_index(op.f("ix_refunds_invoice_id"), "refunds", ["invoice_id"], unique=False)
    op.create_index(
        op.f("ix_refunds_organization_id"), "refunds", ["organization_id"], unique=False
    )
    op.create_index(
        "ix_refunds_payment_created",
        "refunds",
        ["organization_id", "payment_id", "created_at"],
        unique=False,
    )
    op.create_index(op.f("ix_refunds_payment_id"), "refunds", ["payment_id"], unique=False)
    op.create_index(
        op.f("ix_refunds_provider_refund_id"), "refunds", ["provider_refund_id"], unique=False
    )
    op.create_table(
        "financial_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), nullable=False),
        sa.Column("payment_id", sa.String(length=64), nullable=True),
        sa.Column("refund_id", sa.String(length=64), nullable=True),
        sa.Column(
            "subject",
            sa.Enum("INVOICE", "PAYMENT", "REFUND", name="financial_event_subject"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("provider_event_id", sa.String(length=200), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("actor_user_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "(subject = 'INVOICE' AND payment_id IS NULL AND refund_id IS NULL) OR (subject = 'PAYMENT' AND payment_id IS NOT NULL AND refund_id IS NULL) OR (subject = 'REFUND' AND payment_id IS NULL AND refund_id IS NOT NULL)",
            name="ck_financial_events_subject_reference",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "invoice_id"],
            ["invoices.organization_id", "invoices.id"],
            name="fk_financial_events_invoice",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "payment_id"],
            ["payments.organization_id", "payments.id"],
            name="fk_financial_events_payment",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "refund_id"],
            ["refunds.organization_id", "refunds.id"],
            name="fk_financial_events_refund",
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_financial_events_organization_id"),
        sa.UniqueConstraint(
            "organization_id", "idempotency_key", name="uq_financial_events_idempotency"
        ),
        sa.UniqueConstraint(
            "organization_id", "provider_event_id", name="uq_financial_events_provider_event"
        ),
    )
    op.create_index(
        "ix_financial_events_invoice_created",
        "financial_events",
        ["organization_id", "invoice_id", "created_at"],
        unique=False,
    )
    op.create_index(
        op.f("ix_financial_events_invoice_id"), "financial_events", ["invoice_id"], unique=False
    )
    op.create_index(
        op.f("ix_financial_events_organization_id"),
        "financial_events",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_financial_events_payment_id"), "financial_events", ["payment_id"], unique=False
    )
    op.create_index(
        op.f("ix_financial_events_provider_event_id"),
        "financial_events",
        ["provider_event_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_financial_events_refund_id"), "financial_events", ["refund_id"], unique=False
    )

    if op.get_bind().dialect.name == "postgresql":
        enable_postgresql_rls()
    install_history_protections()
    # ### end Alembic commands ###


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    remove_history_protections()
    if op.get_bind().dialect.name == "postgresql":
        disable_postgresql_rls()
    op.drop_index(op.f("ix_financial_events_refund_id"), table_name="financial_events")
    op.drop_index(op.f("ix_financial_events_provider_event_id"), table_name="financial_events")
    op.drop_index(op.f("ix_financial_events_payment_id"), table_name="financial_events")
    op.drop_index(op.f("ix_financial_events_organization_id"), table_name="financial_events")
    op.drop_index(op.f("ix_financial_events_invoice_id"), table_name="financial_events")
    op.drop_index("ix_financial_events_invoice_created", table_name="financial_events")
    op.drop_table("financial_events")
    op.drop_index(op.f("ix_refunds_provider_refund_id"), table_name="refunds")
    op.drop_index(op.f("ix_refunds_payment_id"), table_name="refunds")
    op.drop_index("ix_refunds_payment_created", table_name="refunds")
    op.drop_index(op.f("ix_refunds_organization_id"), table_name="refunds")
    op.drop_index(op.f("ix_refunds_invoice_id"), table_name="refunds")
    op.drop_table("refunds")
    op.drop_index(op.f("ix_payments_provider_payment_id"), table_name="payments")
    op.drop_index(op.f("ix_payments_organization_id"), table_name="payments")
    op.drop_index(op.f("ix_payments_invoice_id"), table_name="payments")
    op.drop_index("ix_payments_invoice_created", table_name="payments")
    op.drop_table("payments")
    op.drop_index(op.f("ix_invoice_lines_package_offer_id"), table_name="invoice_lines")
    op.drop_index(op.f("ix_invoice_lines_organization_id"), table_name="invoice_lines")
    op.drop_index(op.f("ix_invoice_lines_membership_plan_id"), table_name="invoice_lines")
    op.drop_index(op.f("ix_invoice_lines_invoice_id"), table_name="invoice_lines")
    op.drop_index("ix_invoice_lines_invoice", table_name="invoice_lines")
    op.drop_table("invoice_lines")
    op.drop_index("ix_invoices_status_created", table_name="invoices")
    op.drop_index(op.f("ix_invoices_organization_id"), table_name="invoices")
    op.drop_index(op.f("ix_invoices_location_id"), table_name="invoices")
    op.drop_index(op.f("ix_invoices_client_id"), table_name="invoices")
    op.drop_index("ix_invoices_client_created", table_name="invoices")
    op.drop_table("invoices")
    with op.batch_alter_table("clients") as batch_op:
        batch_op.drop_constraint("uq_clients_stripe_customer", type_="unique")
        batch_op.drop_index("ix_clients_stripe_customer_id")
        batch_op.drop_column("stripe_customer_id")
    if op.get_bind().dialect.name == "postgresql":
        for enum_name in (
            "financial_event_subject",
            "refund_status",
            "payment_status",
            "payment_provider",
            "invoice_item_type",
            "invoice_status",
        ):
            sa.Enum(name=enum_name).drop(op.get_bind(), checkfirst=True)
    # ### end Alembic commands ###
