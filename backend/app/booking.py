"""Atomic, resource-aware appointment booking."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from .audit import record_audit_event, record_system_audit_event
from .authorization import role_sees_all_locations
from .availability import reservation_window_is_open
from .communications import queue_appointment_notifications
from .dependencies import Principal, require_location_access
from .eligibility import evaluate_client_eligibility
from .models import (
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    Client,
    CommunicationKind,
    Location,
    OrganizationMembership,
    OrganizationRole,
    Resource,
    ResourceOperationTask,
    ResourceStatus,
    ResourceTaskStatus,
    Service,
    ServiceResource,
    StaffProfile,
)
from .schemas import AppointmentCreate


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _same_booking_start(
    stored_start: datetime,
    requested_start: datetime,
    location_timezone: str,
) -> bool:
    if stored_start.tzinfo is None or stored_start.utcoffset() is None:
        requested_wall_time = requested_start.astimezone(ZoneInfo(location_timezone)).replace(
            tzinfo=None
        )
        return stored_start == requested_wall_time
    return _as_utc(stored_start) == _as_utc(requested_start)


def validate_staff(session: Session, organization_id: str, location_id: str, user_id: str) -> None:
    """The assigned team member must be active staff who works at the session's location."""
    membership = session.execute(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.active.is_(True),
            OrganizationMembership.role != OrganizationRole.CLIENT,
        )
    ).scalar_one_or_none()
    if membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Team member not found")
    if role_sees_all_locations(membership.role):
        return
    assigned = session.execute(
        select(StaffProfile.id).where(
            StaffProfile.organization_id == organization_id,
            StaffProfile.user_id == user_id,
            StaffProfile.location_id == location_id,
            StaffProfile.active.is_(True),
        )
    ).first()
    if assigned is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Team member does not work at this location"
        )


def _create_appointment(
    session: Session,
    *,
    organization_id: str,
    request: AppointmentCreate,
    appointment_status: AppointmentStatus,
    source: str,
    actor_user_id: str | None,
    booking_idempotency_key: str | None = None,
    require_eligibility: bool,
) -> tuple[Appointment, str, datetime, datetime]:
    location = session.execute(
        select(Location).where(
            Location.id == request.location_id,
            Location.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    client = session.execute(
        select(Client).where(
            Client.id == request.client_id,
            Client.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    service = session.execute(
        select(Service).where(
            Service.id == request.service_id,
            Service.organization_id == organization_id,
        )
    ).scalar_one_or_none()
    resource = session.execute(
        select(Resource)
        .where(
            Resource.id == request.resource_id,
            Resource.organization_id == organization_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if location is None or client is None or service is None or resource is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Booking record not found"
        )
    if service.location_id != request.location_id or resource.location_id != request.location_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Service and resource must belong to the selected location",
        )
    if request.staff_user_id:
        validate_staff(session, organization_id, request.location_id, request.staff_user_id)
    if require_eligibility:
        eligibility = evaluate_client_eligibility(session, client, service)
        if not eligibility.eligible:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Client is not eligible: " + "; ".join(eligibility.blocking_reasons),
            )
    if not location.active or not service.active or resource.status != ResourceStatus.AVAILABLE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Service or resource is unavailable",
        )
    blocking_task = session.execute(
        select(ResourceOperationTask.id).where(
            ResourceOperationTask.organization_id == organization_id,
            ResourceOperationTask.resource_id == resource.id,
            ResourceOperationTask.blocks_booking.is_(True),
            ResourceOperationTask.status.in_(
                (ResourceTaskStatus.OPEN, ResourceTaskStatus.IN_PROGRESS)
            ),
        )
    ).first()
    if blocking_task is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Resource has an active booking-blocking task",
        )
    if request.starts_at.tzinfo is None or request.starts_at.utcoffset() is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Appointment start time must include a timezone",
        )
    if request.starts_at <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Appointment start time must be in the future",
        )
    if not reservation_window_is_open(
        session,
        location,
        request.starts_at,
        service.duration_minutes,
        service.setup_buffer_minutes,
        service.turnaround_buffer_minutes,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Appointment falls outside location operating hours",
        )

    capability = session.execute(
        select(ServiceResource).where(
            ServiceResource.organization_id == organization_id,
            ServiceResource.service_id == service.id,
            ServiceResource.resource_id == resource.id,
        )
    ).scalar_one_or_none()
    if capability is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Resource is not compatible with this service",
        )

    starts_at = request.starts_at
    ends_at = starts_at + timedelta(minutes=service.duration_minutes)
    reserved_from = starts_at - timedelta(minutes=service.setup_buffer_minutes)
    reserved_to = ends_at + timedelta(minutes=service.turnaround_buffer_minutes)
    overlap = session.execute(
        select(AppointmentResource.id).where(
            AppointmentResource.organization_id == organization_id,
            AppointmentResource.resource_id == resource.id,
            and_(
                AppointmentResource.reserved_from < reserved_to,
                AppointmentResource.reserved_to > reserved_from,
            ),
        )
    ).first()
    if overlap is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Resource is already reserved during the required service window",
        )

    appointment = Appointment(
        id=str(uuid.uuid4()),
        organization_id=organization_id,
        location_id=location.id,
        client_id=client.id,
        service_id=service.id,
        starts_at=starts_at,
        ends_at=ends_at,
        status=appointment_status,
        source=source,
        booking_idempotency_key=booking_idempotency_key,
        notes=request.notes,
        staff_user_id=request.staff_user_id or None,
        created_by_user_id=actor_user_id,
    )
    reservation = AppointmentResource(
        id=str(uuid.uuid4()),
        organization_id=organization_id,
        appointment_id=appointment.id,
        resource_id=resource.id,
        reserved_from=reserved_from,
        reserved_to=reserved_to,
    )
    session.add_all((appointment, reservation))
    return appointment, resource.id, reserved_from, reserved_to


def create_appointment(
    session: Session, principal: Principal, request: AppointmentCreate
) -> Appointment:
    require_location_access(principal, request.location_id)
    appointment, resource_id, reserved_from, reserved_to = _create_appointment(
        session,
        organization_id=principal.organization_id,
        request=request,
        appointment_status=AppointmentStatus.CONFIRMED,
        source="staff",
        actor_user_id=principal.user_id,
        require_eligibility=True,
    )
    record_audit_event(
        session,
        principal,
        action="appointment.create",
        entity_type="appointment",
        entity_id=appointment.id,
        detail={
            "location_id": appointment.location_id,
            "resource_id": resource_id,
            "reserved_from": reserved_from,
            "reserved_to": reserved_to,
        },
    )
    session.flush()
    queue_appointment_notifications(
        session,
        appointment=appointment,
        kind=CommunicationKind.APPOINTMENT_CONFIRMATION,
        key_suffix="confirmation",
        actor=principal.role.value,
    )
    session.flush()
    return appointment


def _replay_customer_appointment(
    session: Session,
    existing: Appointment,
    request: AppointmentCreate,
) -> Appointment:
    location = session.get(Location, existing.location_id)
    reservation = session.execute(
        select(AppointmentResource).where(AppointmentResource.appointment_id == existing.id)
    ).scalar_one_or_none()
    if (
        existing.client_id != request.client_id
        or existing.location_id != request.location_id
        or existing.service_id != request.service_id
        or location is None
        or not _same_booking_start(
            existing.starts_at,
            request.starts_at,
            location.timezone,
        )
        or reservation is None
        or reservation.resource_id != request.resource_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency key was already used for a different booking",
        )
    return existing


def create_customer_appointment(
    session: Session,
    *,
    organization_id: str,
    request: AppointmentCreate,
    appointment_status: AppointmentStatus,
    source: str,
    actor_user_id: str | None,
    booking_idempotency_key: str,
    require_eligibility: bool,
) -> Appointment:
    existing = session.execute(
        select(Appointment).where(
            Appointment.organization_id == organization_id,
            Appointment.booking_idempotency_key == booking_idempotency_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return _replay_customer_appointment(session, existing, request)

    session.execute(
        select(Resource)
        .where(
            Resource.organization_id == organization_id,
            Resource.id == request.resource_id,
        )
        .with_for_update()
    ).scalar_one_or_none()
    existing = session.execute(
        select(Appointment).where(
            Appointment.organization_id == organization_id,
            Appointment.booking_idempotency_key == booking_idempotency_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return _replay_customer_appointment(session, existing, request)

    appointment, resource_id, reserved_from, reserved_to = _create_appointment(
        session,
        organization_id=organization_id,
        request=request,
        appointment_status=appointment_status,
        source=source,
        actor_user_id=actor_user_id,
        booking_idempotency_key=booking_idempotency_key,
        require_eligibility=require_eligibility,
    )
    record_system_audit_event(
        session,
        organization_id=organization_id,
        actor=source,
        action="appointment.create",
        entity_type="appointment",
        entity_id=appointment.id,
        detail={
            "location_id": appointment.location_id,
            "resource_id": resource_id,
            "reserved_from": reserved_from,
            "reserved_to": reserved_to,
        },
    )
    session.flush()
    queue_appointment_notifications(
        session,
        appointment=appointment,
        kind=CommunicationKind.APPOINTMENT_CONFIRMATION,
        key_suffix="confirmation",
        actor=source,
    )
    session.flush()
    return appointment
