from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import TenantIsolationError, TenantSession, bind_session_to_organization
from app.models import Client


def test_tenant_reads_only_return_active_organization(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        clients = session.execute(select(Client).order_by(Client.id)).scalars().all()

    assert [client.id for client in clients] == ["client_a"]


def test_tenant_write_rejects_cross_organization_row(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        session.add(
            Client(
                id="client_cross_tenant",
                organization_id="org_b",
                first_name="Blocked",
                last_name="Write",
                email="blocked@example.invalid",
            )
        )

        with pytest.raises(TenantIsolationError, match="Write blocked"):
            session.flush()


def test_tenant_write_populates_missing_organization(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        client = Client(
            id="client_scoped",
            first_name="Scoped",
            last_name="Client",
            email="scoped@example.invalid",
        )
        session.add(client)
        session.flush()

        assert client.organization_id == "org_a"
