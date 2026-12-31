"""Tenant-scoped persistence.

Sessions are request scoped. Every session carries exactly one organization,
which is applied three ways:

1. ORM reads are filtered by ``organization_id``.
2. ORM writes are rejected when they target another organization.
3. PostgreSQL row-level security receives the same organization so the database
   remains the final authority even if application code is bypassed.
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import (
    ORMExecuteState,
    Session,
    SessionTransaction,
    sessionmaker,
    with_loader_criteria,
)
from sqlalchemy.orm.unitofwork import UOWTransaction

from .config import get_settings
from .models import TenantBase
from .tenant_context import get_active_organization_id

TENANT_SETTING = "app.current_organization_id"


class TenantIsolationError(RuntimeError):
    """Raised when a write would cross the organization boundary."""


def _connect_args(database_url: str) -> dict[str, bool]:
    if database_url.startswith("sqlite"):
        return {"check_same_thread": False}
    return {}


def create_database_engine(database_url: str | None = None) -> Engine:
    settings = get_settings()
    url = database_url or settings.database_url
    return create_engine(
        url,
        connect_args=_connect_args(url),
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        pool_timeout=10,
        future=True,
    )


class TenantSession(Session):
    """Session bound to a single organization for its whole lifetime."""

    @property
    def organization_id(self) -> str | None:
        value = self.info.get("organization_id")
        return value if isinstance(value, str) else None


engine = create_database_engine()
SessionLocal = sessionmaker(
    bind=engine, class_=TenantSession, autocommit=False, autoflush=False, expire_on_commit=False
)


def _session_organization_id(session: Session) -> str | None:
    value = session.info.get("organization_id")
    if isinstance(value, str) and value:
        return value
    return get_active_organization_id()


@event.listens_for(TenantSession, "do_orm_execute")
def _apply_tenant_filter(execute_state: ORMExecuteState) -> None:
    if execute_state.execution_options.get("skip_tenant_scope"):
        return
    organization_id = _session_organization_id(execute_state.session)
    if not organization_id:
        return
    if execute_state.is_select or execute_state.is_update or execute_state.is_delete:
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(
                TenantBase,
                lambda model: model.organization_id == organization_id,
                include_aliases=True,
            )
        )


@event.listens_for(TenantSession, "before_flush")
def _validate_tenant_writes(
    session: Session, _flush_context: UOWTransaction, _instances: object | None
) -> None:
    organization_id = _session_organization_id(session)
    if not organization_id:
        return
    for record in set(session.new) | set(session.dirty) | set(session.deleted):
        if not isinstance(record, TenantBase):
            continue
        current = record.organization_id
        if current is None and record not in session.deleted:
            record.organization_id = organization_id
        elif current != organization_id:
            raise TenantIsolationError(
                f"Write blocked: row belongs to {current!r}, session is {organization_id!r}"
            )


@event.listens_for(TenantSession, "after_begin")
def _set_postgres_tenant(
    session: Session, _transaction: SessionTransaction, connection: Connection
) -> None:
    organization_id = _session_organization_id(session)
    if organization_id and connection.dialect.name == "postgresql":
        connection.execute(
            text(f"SELECT set_config('{TENANT_SETTING}', :organization_id, true)"),
            {"organization_id": organization_id},
        )


def bind_session_to_organization(session: Session, organization_id: str) -> None:
    if not organization_id:
        raise ValueError("organization_id is required")
    session.info["organization_id"] = organization_id
    bind = session.get_bind()
    if session.in_transaction() and bind.dialect.name == "postgresql":
        session.execute(
            text(f"SELECT set_config('{TENANT_SETTING}', :organization_id, true)"),
            {"organization_id": organization_id},
            execution_options={"skip_tenant_scope": True},
        )


def open_tenant_session(organization_id: str) -> TenantSession:
    """Open a session already bound to one organization."""
    session = SessionLocal()
    bind_session_to_organization(session, organization_id)
    return session


def tenant_session_scope(organization_id: str) -> Iterator[TenantSession]:
    session = open_tenant_session(organization_id)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
