"""point of sale: products, discounts, sales tax and receipts

Revision ID: c7e3a9f1d2b4
Revises: b4d8f2a6c9e1
Create Date: 2026-11-20 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c7e3a9f1d2b4"
down_revision: str | None = "b4d8f2a6c9e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"
TABLE_NAME = "product_offers"
OLD_LINE_CHECK = (
    "(item_type = 'MEMBERSHIP' AND membership_plan_id IS NOT NULL "
    "AND package_offer_id IS NULL AND billing_interval IS NOT NULL "
    "AND valid_for_days IS NULL) OR "
    "(item_type = 'PACKAGE' AND package_offer_id IS NOT NULL "
    "AND membership_plan_id IS NULL AND billing_interval IS NULL "
    "AND valid_for_days IS NOT NULL AND included_credits > 0)"
)
NEW_LINE_CHECK = (
    OLD_LINE_CHECK + " OR (item_type = 'PRODUCT' AND product_offer_id IS NOT NULL "
    "AND membership_plan_id IS NULL AND package_offer_id IS NULL "
    "AND billing_interval IS NULL AND valid_for_days IS NULL "
    "AND included_credits = 0)"
)


def upgrade() -> None:
    postgres = op.get_bind().dialect.name == "postgresql"
    if postgres:
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE invoice_item_type ADD VALUE IF NOT EXISTS 'PRODUCT'")
            op.execute("ALTER TYPE communication_template_kind ADD VALUE IF NOT EXISTS 'RECEIPT'")
            op.execute("ALTER TYPE communication_message_kind ADD VALUE IF NOT EXISTS 'RECEIPT'")

    op.create_table(
        TABLE_NAME,
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "category",
            sa.Enum("RETAIL", "ADD_ON", "SESSION", name="product_category"),
            nullable=False,
        ),
        sa.Column("price_cents", sa.Integer(), nullable=False),
        sa.Column("taxable", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("organization_id", sa.String(length=64), nullable=False),
        sa.CheckConstraint("price_cents >= 0", name="ck_product_offers_price_non_negative"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id", "id", name="uq_product_offers_organization_id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_product_offers_name"),
    )
    op.create_index(op.f("ix_product_offers_organization_id"), TABLE_NAME, ["organization_id"])

    op.add_column(
        "locations",
        sa.Column("sales_tax_rate_bps", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "invoices",
        sa.Column("discount_cents", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "invoice_lines", sa.Column("product_offer_id", sa.String(length=64), nullable=True)
    )
    op.create_index(
        op.f("ix_invoice_lines_product_offer_id"), "invoice_lines", ["product_offer_id"]
    )
    if postgres:
        op.create_foreign_key(
            "fk_invoice_lines_product_offer",
            "invoice_lines",
            TABLE_NAME,
            ["organization_id", "product_offer_id"],
            ["organization_id", "id"],
        )
        op.drop_constraint("ck_invoice_lines_offer_matches_type", "invoice_lines", type_="check")
        op.create_check_constraint(
            "ck_invoice_lines_offer_matches_type", "invoice_lines", NEW_LINE_CHECK
        )
        op.drop_constraint("ck_invoices_total_matches", "invoices", type_="check")
        op.create_check_constraint(
            "ck_invoices_total_matches",
            "invoices",
            "total_cents = subtotal_cents - discount_cents + tax_cents",
        )
        op.create_check_constraint(
            "ck_invoices_discount_non_negative", "invoices", "discount_cents >= 0"
        )
        op.create_check_constraint(
            "ck_invoices_discount_within_subtotal", "invoices", "discount_cents <= subtotal_cents"
        )
        op.create_check_constraint(
            "ck_locations_sales_tax_rate_range",
            "locations",
            "sales_tax_rate_bps BETWEEN 0 AND 3000",
        )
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
    postgres = op.get_bind().dialect.name == "postgresql"
    if postgres:
        op.drop_constraint("ck_locations_sales_tax_rate_range", "locations", type_="check")
        op.drop_constraint("ck_invoices_discount_within_subtotal", "invoices", type_="check")
        op.drop_constraint("ck_invoices_discount_non_negative", "invoices", type_="check")
        op.drop_constraint("ck_invoices_total_matches", "invoices", type_="check")
        op.create_check_constraint(
            "ck_invoices_total_matches", "invoices", "total_cents = subtotal_cents + tax_cents"
        )
        op.drop_constraint("ck_invoice_lines_offer_matches_type", "invoice_lines", type_="check")
        op.create_check_constraint(
            "ck_invoice_lines_offer_matches_type", "invoice_lines", OLD_LINE_CHECK
        )
        op.drop_constraint("fk_invoice_lines_product_offer", "invoice_lines", type_="foreignkey")
        op.execute(f'DROP POLICY IF EXISTS {TABLE_NAME}_tenant_isolation ON "{TABLE_NAME}"')
    op.drop_index(op.f("ix_invoice_lines_product_offer_id"), table_name="invoice_lines")
    op.drop_column("invoice_lines", "product_offer_id")
    op.drop_column("invoices", "discount_cents")
    op.drop_column("locations", "sales_tax_rate_bps")
    op.drop_index(op.f("ix_product_offers_organization_id"), table_name=TABLE_NAME)
    op.drop_table(TABLE_NAME)
    if postgres:
        op.execute("DROP TYPE IF EXISTS product_category")
