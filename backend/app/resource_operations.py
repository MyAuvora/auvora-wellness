"""Resource sanitation, inspection, and maintenance workflows."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import select

from .audit import record_audit_event
from .communications import queue_appointment_notifications
from .database import TenantSession
from .dependencies import Principal, require_location_access
from .models import (
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    CommunicationKind,
    Resource,
    ResourceOperationTask,
    ResourceStatus,
    ResourceTaskStatus,
    ResourceTaskType,
)
from .schemas import ResourceTaskCreate, ResourceTaskUpdate

ACTIVE_TASK_STATUSES = frozenset({ResourceTaskStatus.OPEN, ResourceTaskStatus.IN_PROGRESS})
TASK_TRANSITIONS: dict[ResourceTaskStatus, frozenset[ResourceTaskStatus]] = {
    ResourceTaskStatus.OPEN: frozenset(
        {
            ResourceTaskStatus.IN_PROGRESS,
            ResourceTaskStatus.COMPLETED,
            ResourceTaskStatus.CANCELED,
        }
    ),
    ResourceTaskStatus.IN_PROGRESS: frozenset(
        {
            ResourceTaskStatus.OPEN,
            ResourceTaskStatus.COMPLETED,
            ResourceTaskStatus.CANCELED,
        }
    ),
}


def _require_resource(session: TenantSession, principal: Principal, resource_id: str) -> Resource:
    resource = session.execute(
        select(Resource).where(
            Resource.organization_id == principal.organization_id,
            Resource.id == resource_id,
        )
    ).scalar_one_or_none()
    if resource is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Resource not found")
    require_location_access(principal, resource.location_id)
    return resource


def _validate_range(
    minimum: float | None,
    maximum: float | None,
) -> None:
    if minimum is not None and maximum is not None and minimum > maximum:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Acceptable minimum cannot exceed acceptable maximum",
        )


def _measurement_is_out_of_range(task: ResourceOperationTask) -> bool:
    if task.measurement_value is None:
        return False
    return (task.acceptable_min is not None and task.measurement_value < task.acceptable_min) or (
        task.acceptable_max is not None and task.measurement_value > task.acceptable_max
    )


def active_blocking_task_exists(
    session: TenantSession,
    resource_id: str,
) -> bool:
    return (
        session.execute(
            select(ResourceOperationTask.id).where(
                ResourceOperationTask.resource_id == resource_id,
                ResourceOperationTask.blocks_booking.is_(True),
                ResourceOperationTask.status.in_(ACTIVE_TASK_STATUSES),
            )
        ).first()
        is not None
    )


def _sync_resource_status(
    session: TenantSession,
    resource: Resource,
    *,
    unsafe_reading: bool = False,
) -> None:
    if unsafe_reading:
        resource.status = ResourceStatus.OUT_OF_SERVICE
    elif active_blocking_task_exists(session, resource.id):
        if resource.status == ResourceStatus.AVAILABLE:
            resource.status = ResourceStatus.MAINTENANCE
    elif resource.status == ResourceStatus.MAINTENANCE:
        resource.status = ResourceStatus.AVAILABLE


def create_resource_task(
    session: TenantSession,
    principal: Principal,
    request: ResourceTaskCreate,
) -> ResourceOperationTask:
    resource = _require_resource(session, principal, request.resource_id)
    _validate_range(request.acceptable_min, request.acceptable_max)
    if request.task_type == ResourceTaskType.CHEMISTRY and not request.measurement_label.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Chemistry tasks require a measurement label",
        )

    if request.appointment_id is not None:
        appointment = session.get(Appointment, request.appointment_id)
        reservation = session.execute(
            select(AppointmentResource.id).where(
                AppointmentResource.appointment_id == request.appointment_id,
                AppointmentResource.resource_id == resource.id,
            )
        ).first()
        if (
            appointment is None
            or appointment.location_id != resource.location_id
            or reservation is None
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Appointment does not reserve the selected resource",
            )

    task = ResourceOperationTask(
        id=str(uuid.uuid4()),
        organization_id=principal.organization_id,
        location_id=resource.location_id,
        resource_id=resource.id,
        appointment_id=request.appointment_id,
        task_type=request.task_type,
        status=ResourceTaskStatus.OPEN,
        priority=request.priority,
        title=request.title.strip(),
        instructions=request.instructions.strip(),
        due_at=request.due_at,
        blocks_booking=request.blocks_booking,
        measurement_label=request.measurement_label.strip(),
        measurement_unit=request.measurement_unit.strip(),
        acceptable_min=request.acceptable_min,
        acceptable_max=request.acceptable_max,
        completion_notes="",
        created_by_user_id=principal.user_id,
    )
    session.add(task)
    if task.blocks_booking and resource.status == ResourceStatus.AVAILABLE:
        resource.status = ResourceStatus.MAINTENANCE
    record_audit_event(
        session,
        principal,
        action="resource_task.create",
        entity_type="resource_task",
        entity_id=task.id,
        detail={
            "resource_id": resource.id,
            "task_type": task.task_type.value,
            "priority": task.priority.value,
            "blocks_booking": task.blocks_booking,
        },
    )
    session.flush()
    return task


def update_resource_task(
    session: TenantSession,
    principal: Principal,
    task: ResourceOperationTask,
    request: ResourceTaskUpdate,
) -> ResourceOperationTask:
    require_location_access(principal, task.location_id)
    resource = _require_resource(session, principal, task.resource_id)
    fields = request.model_fields_set
    if task.status not in ACTIVE_TASK_STATUSES and fields:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Completed or canceled tasks cannot be changed",
        )

    previous_status = task.status
    if request.status is not None and request.status != previous_status:
        allowed_targets = TASK_TRANSITIONS.get(previous_status, frozenset())
        if request.status not in allowed_targets:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(f"Cannot move task from {previous_status.value} to {request.status.value}"),
            )
        task.status = request.status
        if request.status == ResourceTaskStatus.IN_PROGRESS and task.started_at is None:
            task.started_at = datetime.now(timezone.utc)

    if "priority" in fields and request.priority is not None:
        task.priority = request.priority
    if "title" in fields and request.title is not None:
        task.title = request.title.strip()
    if "instructions" in fields and request.instructions is not None:
        task.instructions = request.instructions.strip()
    if "due_at" in fields:
        task.due_at = request.due_at
    if "blocks_booking" in fields and request.blocks_booking is not None:
        task.blocks_booking = request.blocks_booking
    if "measurement_label" in fields and request.measurement_label is not None:
        task.measurement_label = request.measurement_label.strip()
    if "measurement_unit" in fields and request.measurement_unit is not None:
        task.measurement_unit = request.measurement_unit.strip()
    if "acceptable_min" in fields:
        task.acceptable_min = request.acceptable_min
    if "acceptable_max" in fields:
        task.acceptable_max = request.acceptable_max
    if "measurement_value" in fields:
        task.measurement_value = request.measurement_value
    if "completion_notes" in fields and request.completion_notes is not None:
        task.completion_notes = request.completion_notes.strip()

    _validate_range(task.acceptable_min, task.acceptable_max)
    if task.task_type == ResourceTaskType.CHEMISTRY and not task.measurement_label:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Chemistry tasks require a measurement label",
        )

    unsafe_reading = False
    if task.status == ResourceTaskStatus.COMPLETED:
        if task.measurement_label and task.measurement_value is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A measurement value is required to complete this task",
            )
        task.started_at = task.started_at or datetime.now(timezone.utc)
        task.completed_at = datetime.now(timezone.utc)
        task.completed_by_user_id = principal.user_id
        unsafe_reading = _measurement_is_out_of_range(task)

    session.flush()
    _sync_resource_status(session, resource, unsafe_reading=unsafe_reading)
    if (
        task.status == ResourceTaskStatus.COMPLETED
        and task.task_type == ResourceTaskType.TURNAROUND
        and task.appointment_id is not None
    ):
        remaining = session.execute(
            select(ResourceOperationTask.id).where(
                ResourceOperationTask.appointment_id == task.appointment_id,
                ResourceOperationTask.task_type == ResourceTaskType.TURNAROUND,
                ResourceOperationTask.status.in_(ACTIVE_TASK_STATUSES),
            )
        ).first()
        appointment = session.get(Appointment, task.appointment_id)
        if (
            remaining is None
            and appointment is not None
            and appointment.status == AppointmentStatus.TURNAROUND_REQUIRED
        ):
            appointment.status = AppointmentStatus.COMPLETED
            record_audit_event(
                session,
                principal,
                action="appointment.status.update",
                entity_type="appointment",
                entity_id=appointment.id,
                detail={
                    "from": AppointmentStatus.TURNAROUND_REQUIRED.value,
                    "to": AppointmentStatus.COMPLETED.value,
                    "resource_task_id": task.id,
                },
            )
            queue_appointment_notifications(
                session,
                appointment=appointment,
                kind=CommunicationKind.POST_VISIT,
                key_suffix="post-visit",
                actor=principal.role.value,
            )

    record_audit_event(
        session,
        principal,
        action="resource_task.update",
        entity_type="resource_task",
        entity_id=task.id,
        detail={
            "fields": sorted(fields),
            "from_status": previous_status.value,
            "to_status": task.status.value,
            "resource_status": resource.status.value,
            "measurement_out_of_range": unsafe_reading,
        },
    )
    session.flush()
    return task


def create_turnaround_tasks(
    session: TenantSession,
    principal: Principal,
    appointment: Appointment,
) -> list[ResourceOperationTask]:
    reservations = list(
        session.execute(
            select(AppointmentResource).where(AppointmentResource.appointment_id == appointment.id)
        ).scalars()
    )
    tasks: list[ResourceOperationTask] = []
    for reservation in reservations:
        existing = session.execute(
            select(ResourceOperationTask).where(
                ResourceOperationTask.appointment_id == appointment.id,
                ResourceOperationTask.resource_id == reservation.resource_id,
                ResourceOperationTask.task_type == ResourceTaskType.TURNAROUND,
            )
        ).scalar_one_or_none()
        if existing is not None:
            tasks.append(existing)
            continue
        resource = _require_resource(session, principal, reservation.resource_id)
        task = ResourceOperationTask(
            id=str(uuid.uuid4()),
            organization_id=principal.organization_id,
            location_id=appointment.location_id,
            resource_id=resource.id,
            appointment_id=appointment.id,
            task_type=ResourceTaskType.TURNAROUND,
            status=ResourceTaskStatus.OPEN,
            title=f"Turn around {resource.name}",
            instructions="Complete the required cleaning and reset before reopening.",
            due_at=reservation.reserved_to,
            blocks_booking=True,
            completion_notes="",
            created_by_user_id=principal.user_id,
        )
        session.add(task)
        if resource.status == ResourceStatus.AVAILABLE:
            resource.status = ResourceStatus.MAINTENANCE
        record_audit_event(
            session,
            principal,
            action="resource_task.create",
            entity_type="resource_task",
            entity_id=task.id,
            detail={
                "resource_id": resource.id,
                "appointment_id": appointment.id,
                "task_type": task.task_type.value,
                "blocks_booking": True,
            },
        )
        tasks.append(task)
    session.flush()
    return tasks


def require_turnaround_complete(
    session: TenantSession,
    appointment: Appointment,
) -> None:
    pending = session.execute(
        select(ResourceOperationTask.id).where(
            ResourceOperationTask.appointment_id == appointment.id,
            ResourceOperationTask.task_type == ResourceTaskType.TURNAROUND,
            ResourceOperationTask.status.in_(ACTIVE_TASK_STATUSES),
        )
    ).first()
    if pending is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Complete or cancel all turnaround tasks before closing the appointment",
        )
