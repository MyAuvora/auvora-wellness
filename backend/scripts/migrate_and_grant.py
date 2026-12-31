from __future__ import annotations

from pathlib import Path

import psycopg
from alembic.config import Config
from psycopg import sql
from sqlalchemy.engine import make_url

from alembic import command
from app.config import get_settings


def psycopg_url(database_url: str) -> str:
    return make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)


def grant_runtime_access() -> None:
    settings = get_settings()
    migration_url = make_url(settings.schema_database_url)
    runtime_url = make_url(settings.database_url)
    if migration_url.get_backend_name() != "postgresql":
        return
    if not runtime_url.username:
        raise RuntimeError("DATABASE_URL must include a runtime database role")
    if runtime_url.username == migration_url.username:
        return

    role = sql.Identifier(runtime_url.username)
    with psycopg.connect(psycopg_url(settings.schema_database_url), autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(connection.info.dbname), role
                )
            )
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
            cursor.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}"
                ).format(role)
            )
            for table_name in ("credit_ledger_entries", "client_accounts"):
                cursor.execute(
                    sql.SQL("REVOKE UPDATE, DELETE ON {} FROM {}").format(
                        sql.Identifier(table_name), role
                    )
                )
            for table_name in ("invoice_lines", "financial_events"):
                cursor.execute(
                    sql.SQL("REVOKE UPDATE, DELETE ON {} FROM {}").format(
                        sql.Identifier(table_name), role
                    )
                )
            for table_name in ("invoices", "payments", "refunds"):
                cursor.execute(
                    sql.SQL("REVOKE DELETE ON {} FROM {}").format(sql.Identifier(table_name), role)
                )
            cursor.execute(
                sql.SQL(
                    "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO {}"
                ).format(role)
            )
            cursor.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
                ).format(role)
            )
            cursor.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
                    "GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {}"
                ).format(role)
            )


def main() -> None:
    backend_root = Path(__file__).resolve().parents[1]
    alembic_config = Config(backend_root / "alembic.ini")
    command.upgrade(alembic_config, "head")
    grant_runtime_access()


if __name__ == "__main__":
    main()
