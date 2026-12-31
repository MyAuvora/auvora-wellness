"""enforce tenant RLS and resource reservation windows

Revision ID: 8f2d1599cc91
Revises: 44abf57c6e66
Create Date: 2026-09-08 22:33:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "8f2d1599cc91"
down_revision: str | None = "44abf57c6e66"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_SETTING = "app.current_organization_id"
RESOURCE_WINDOW_CONSTRAINT = "ex_appointment_resources_no_overlap"
TENANT_TABLES: tuple[str, ...] = (
    "locations",
    "location_hours",
    "organization_memberships",
    "staff_profiles",
    "modalities",
    "services",
    "resources",
    "service_resources",
    "clients",
    "appointments",
    "appointment_resources",
    "audit_events",
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    for table_name in TENANT_TABLES:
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

    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.execute(
        f"""
        ALTER TABLE appointment_resources
        ADD CONSTRAINT {RESOURCE_WINDOW_CONSTRAINT}
        EXCLUDE USING gist (
            organization_id WITH =,
            resource_id WITH =,
            tstzrange(reserved_from, reserved_to, '[)') WITH &&
        )
        """
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        f"ALTER TABLE appointment_resources DROP CONSTRAINT IF EXISTS {RESOURCE_WINDOW_CONSTRAINT}"
    )
    for table_name in reversed(TENANT_TABLES):
        op.execute(f'DROP POLICY IF EXISTS {table_name}_tenant_isolation ON "{table_name}"')
        op.execute(f'ALTER TABLE "{table_name}" NO FORCE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table_name}" DISABLE ROW LEVEL SECURITY')
