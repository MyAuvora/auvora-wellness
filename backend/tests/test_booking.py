from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.availability import list_availability
from app.booking import create_appointment
from app.database import TenantSession, bind_session_to_organization
from app.dependencies import Principal
from app.models import AppointmentResource, OrganizationRole
from app.schemas import AppointmentCreate


def owner_principal() -> Principal:
    return Principal(
        organization_id="org_a",
        organization_slug="unwind-chiropractic",
        user_id="user_owner",
        clerk_user_id="clerk_owner",
        role=OrganizationRole.OWNER,
        location_ids=(),
        all_locations=True,
        development=False,
    )


def booking_request(starts_at: datetime) -> AppointmentCreate:
    return AppointmentCreate(
        location_id="loc_a",
        client_id="client_a",
        service_id="svc_a",
        resource_id="res_a",
        starts_at=starts_at,
        notes="First float session",
    )


def test_booking_reserves_setup_and_turnaround_buffers(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        appointment = create_appointment(session, owner_principal(), booking_request(future_start))
        reservation = session.execute(select(AppointmentResource)).scalar_one()

        assert appointment.ends_at == future_start + timedelta(minutes=60)
        assert reservation.reserved_from == (future_start - timedelta(minutes=10)).replace(
            tzinfo=None
        )
        assert reservation.reserved_to == (future_start + timedelta(minutes=80)).replace(
            tzinfo=None
        )


def test_booking_rejects_overlap_with_buffered_resource_window(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        create_appointment(session, owner_principal(), booking_request(future_start))
        session.flush()

        overlapping = booking_request(future_start + timedelta(minutes=75))
        with pytest.raises(HTTPException) as error:
            create_appointment(session, owner_principal(), overlapping)

        assert error.value.status_code == 409
        assert "already reserved" in error.value.detail


def test_booking_cannot_reference_another_organization(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        request = booking_request(future_start)
        request.client_id = "client_b"

        with pytest.raises(HTTPException) as error:
            create_appointment(session, owner_principal(), request)

        assert error.value.status_code == 404


def test_booking_rejects_start_in_the_past(seeded_factory: sessionmaker[TenantSession]) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        past_start = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(
            hours=1
        )
        with pytest.raises(HTTPException) as error:
            create_appointment(session, owner_principal(), booking_request(past_start))

        assert error.value.status_code == 409
        assert error.value.detail == "Appointment start time must be in the future"


def test_availability_excludes_past_slots(seeded_factory: sessionmaker[TenantSession]) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        today = datetime.now(timezone.utc).date()
        now = datetime.now(timezone.utc)
        for booking_date in (today - timedelta(days=1), today):
            response = list_availability(
                session,
                owner_principal(),
                location_id="loc_a",
                service_id="svc_a",
                booking_date=booking_date,
            )
            assert all(slot.starts_at > now for slot in response.slots)
