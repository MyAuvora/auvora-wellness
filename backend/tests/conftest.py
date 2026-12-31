from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import sessionmaker

from app import database, delivery, dependencies, main, messaging_setup, public_api
from app.database import TenantSession
from app.models import (
    Base,
    Client,
    Location,
    LocationHours,
    Modality,
    Organization,
    Resource,
    ResourceKind,
    ResourceStatus,
    Service,
    ServiceResource,
)


@pytest.fixture
def database_engine(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def session_factory(
    database_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> sessionmaker[TenantSession]:
    factory = sessionmaker(
        bind=database_engine,
        class_=TenantSession,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(dependencies, "SessionLocal", factory)
    monkeypatch.setattr(main, "engine", database_engine)
    monkeypatch.setattr(public_api, "SessionLocal", factory)
    monkeypatch.setattr(delivery, "SessionLocal", factory)
    monkeypatch.setattr(messaging_setup, "SessionLocal", factory)
    return factory


@pytest.fixture
def seeded_factory(
    session_factory: sessionmaker[TenantSession],
) -> sessionmaker[TenantSession]:
    with session_factory() as session:
        organizations = [
            Organization(
                id="org_a",
                name="Unwind Chiropractic & Wellness",
                slug="unwind-chiropractic",
                clerk_organization_id="org_a",
            ),
            Organization(
                id="org_b",
                name="Bayshore Physical Therapy",
                slug="bayshore-pt",
                clerk_organization_id="org_b",
            ),
        ]
        locations = [
            Location(
                id="loc_a",
                organization_id="org_a",
                name="Winter Park",
                slug="winter-park",
            ),
            Location(
                id="loc_b",
                organization_id="org_b",
                name="Lake Nona",
                slug="lake-nona",
            ),
        ]
        location_hours = [
            LocationHours(
                id=f"hours_{organization_suffix}_{day_of_week}",
                organization_id=f"org_{organization_suffix}",
                location_id=f"loc_{organization_suffix}",
                day_of_week=day_of_week,
                opens_at=time(8),
                closes_at=time(20),
            )
            for organization_suffix in ("a", "b")
            for day_of_week in range(7)
        ]
        modalities = [
            Modality(
                id="mod_a",
                organization_id="org_a",
                key="float",
                name="Float Therapy",
            ),
            Modality(
                id="mod_b",
                organization_id="org_b",
                key="sauna",
                name="Infrared Sauna",
            ),
        ]
        services = [
            Service(
                id="svc_a",
                organization_id="org_a",
                location_id="loc_a",
                modality_id="mod_a",
                name="60-Minute Float",
                duration_minutes=60,
                setup_buffer_minutes=10,
                turnaround_buffer_minutes=20,
                price_cents=7900,
            ),
            Service(
                id="svc_b",
                organization_id="org_b",
                location_id="loc_b",
                modality_id="mod_b",
                name="Infrared Sauna",
                duration_minutes=40,
                setup_buffer_minutes=5,
                turnaround_buffer_minutes=15,
                price_cents=3900,
            ),
        ]
        resources = [
            Resource(
                id="res_a",
                organization_id="org_a",
                location_id="loc_a",
                modality_id="mod_a",
                name="Float Suite 1",
                kind=ResourceKind.ROOM,
                status=ResourceStatus.AVAILABLE,
            ),
            Resource(
                id="res_b",
                organization_id="org_b",
                location_id="loc_b",
                modality_id="mod_b",
                name="Sauna Cabin 1",
                kind=ResourceKind.EQUIPMENT,
                status=ResourceStatus.AVAILABLE,
            ),
        ]
        clients = [
            Client(
                id="client_a",
                organization_id="org_a",
                first_name="Maya",
                last_name="Brooks",
                email="maya@example.invalid",
                home_location_id="loc_a",
            ),
            Client(
                id="client_b",
                organization_id="org_b",
                first_name="Jordan",
                last_name="Lee",
                email="jordan@example.invalid",
                home_location_id="loc_b",
            ),
        ]
        capabilities = [
            ServiceResource(
                id="cap_a",
                organization_id="org_a",
                service_id="svc_a",
                resource_id="res_a",
            ),
            ServiceResource(
                id="cap_b",
                organization_id="org_b",
                service_id="svc_b",
                resource_id="res_b",
            ),
        ]
        session.add_all(organizations)
        session.flush()
        session.add_all(locations + location_hours + modalities)
        session.flush()
        session.add_all(services + resources + clients)
        session.flush()
        session.add_all(capabilities)
        session.commit()
    return session_factory


@pytest.fixture
def future_start() -> datetime:
    tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(17), tzinfo=timezone.utc)
