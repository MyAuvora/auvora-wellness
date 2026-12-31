"""Resource-aware appointment availability."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .dependencies import Principal, require_location_access
from .models import (
    AppointmentResource,
    Location,
    LocationHours,
    Resource,
    ResourceOperationTask,
    ResourceStatus,
    ResourceTaskStatus,
    Service,
    ServiceResource,
)
from .schemas import AvailabilityResponse, AvailabilitySlot

SLOT_INTERVAL_MINUTES = 15


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _operating_window(
    session: Session, location: Location, booking_date: date
) -> tuple[datetime, datetime] | None:
    hours = session.execute(
        select(LocationHours).where(
            LocationHours.location_id == location.id,
            LocationHours.day_of_week == booking_date.weekday(),
        )
    ).scalar_one_or_none()
    if hours is None or hours.closed:
        return None
    location_timezone = ZoneInfo(location.timezone)
    opens_at = datetime.combine(booking_date, hours.opens_at, tzinfo=location_timezone)
    closes_at = datetime.combine(booking_date, hours.closes_at, tzinfo=location_timezone)
    if closes_at <= opens_at:
        closes_at += timedelta(days=1)
    return opens_at.astimezone(timezone.utc), closes_at.astimezone(timezone.utc)


def reservation_window_is_open(
    session: Session,
    location: Location,
    starts_at: datetime,
    duration_minutes: int,
    setup_buffer_minutes: int,
    turnaround_buffer_minutes: int,
) -> bool:
    starts_at_utc = _as_utc(starts_at)
    local_date = starts_at_utc.astimezone(ZoneInfo(location.timezone)).date()
    operating_window = _operating_window(session, location, local_date)
    if operating_window is None:
        return False
    opens_at, closes_at = operating_window
    reserved_from = starts_at_utc - timedelta(minutes=setup_buffer_minutes)
    reserved_to = starts_at_utc + timedelta(minutes=duration_minutes + turnaround_buffer_minutes)
    return reserved_from >= opens_at and reserved_to <= closes_at


def _list_availability(
    session: Session,
    *,
    location_id: str,
    service_id: str,
    booking_date: date,
) -> AvailabilityResponse:
    location = session.get(Location, location_id)
    service = session.get(Service, service_id)
    if location is None or service is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Service not found")
    if service.location_id != location.id or not location.active or not service.active:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Service is unavailable")

    operating_window = _operating_window(session, location, booking_date)
    if operating_window is None:
        return AvailabilityResponse(
            location_id=location.id,
            service_id=service.id,
            date=booking_date,
            timezone=location.timezone,
            slots=[],
        )
    opens_at, closes_at = operating_window

    resources = list(
        session.execute(
            select(Resource)
            .join(ServiceResource, ServiceResource.resource_id == Resource.id)
            .where(
                ServiceResource.service_id == service.id,
                Resource.location_id == location.id,
                Resource.status == ResourceStatus.AVAILABLE,
                Resource.id.not_in(
                    select(ResourceOperationTask.resource_id).where(
                        ResourceOperationTask.blocks_booking.is_(True),
                        ResourceOperationTask.status.in_(
                            (ResourceTaskStatus.OPEN, ResourceTaskStatus.IN_PROGRESS)
                        ),
                    )
                ),
            )
            .order_by(Resource.name)
        ).scalars()
    )
    resource_ids = [resource.id for resource in resources]
    if not resource_ids:
        return AvailabilityResponse(
            location_id=location.id,
            service_id=service.id,
            date=booking_date,
            timezone=location.timezone,
            slots=[],
        )

    reservations = list(
        session.execute(
            select(
                AppointmentResource.resource_id,
                AppointmentResource.reserved_from,
                AppointmentResource.reserved_to,
            ).where(
                AppointmentResource.resource_id.in_(resource_ids),
                AppointmentResource.reserved_from < closes_at,
                AppointmentResource.reserved_to > opens_at,
            )
        )
    )
    occupied_by_resource: dict[str, list[tuple[datetime, datetime]]] = {
        resource_id: [] for resource_id in resource_ids
    }
    for resource_id, reserved_from, reserved_to in reservations:
        occupied_by_resource[resource_id].append((_as_utc(reserved_from), _as_utc(reserved_to)))

    first_start = opens_at + timedelta(minutes=service.setup_buffer_minutes)
    minute_remainder = first_start.minute % SLOT_INTERVAL_MINUTES
    if minute_remainder:
        first_start += timedelta(minutes=SLOT_INTERVAL_MINUTES - minute_remainder)
    first_start = first_start.replace(second=0, microsecond=0)
    slots: list[AvailabilitySlot] = []
    starts_at = first_start
    now = datetime.now(timezone.utc)
    while True:
        ends_at = starts_at + timedelta(minutes=service.duration_minutes)
        reserved_from = starts_at - timedelta(minutes=service.setup_buffer_minutes)
        reserved_to = ends_at + timedelta(minutes=service.turnaround_buffer_minutes)
        if reserved_to > closes_at:
            break
        if starts_at <= now:
            starts_at += timedelta(minutes=SLOT_INTERVAL_MINUTES)
            continue
        available_resource_ids = [
            resource_id
            for resource_id in resource_ids
            if not any(
                occupied_from < reserved_to and occupied_to > reserved_from
                for occupied_from, occupied_to in occupied_by_resource[resource_id]
            )
        ]
        if available_resource_ids:
            slots.append(
                AvailabilitySlot(
                    starts_at=starts_at,
                    ends_at=ends_at,
                    resource_ids=available_resource_ids,
                )
            )
        starts_at += timedelta(minutes=SLOT_INTERVAL_MINUTES)

    return AvailabilityResponse(
        location_id=location.id,
        service_id=service.id,
        date=booking_date,
        timezone=location.timezone,
        slots=slots,
    )


def list_availability(
    session: Session,
    principal: Principal,
    *,
    location_id: str,
    service_id: str,
    booking_date: date,
) -> AvailabilityResponse:
    require_location_access(principal, location_id)
    return _list_availability(
        session,
        location_id=location_id,
        service_id=service_id,
        booking_date=booking_date,
    )


def list_public_availability(
    session: Session,
    *,
    location_id: str,
    service_id: str,
    booking_date: date,
) -> AvailabilityResponse:
    return _list_availability(
        session,
        location_id=location_id,
        service_id=service_id,
        booking_date=booking_date,
    )
