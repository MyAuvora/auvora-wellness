"""Tenant-safe operational reporting for Wellness CRM owners and managers."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select

from .authorization import Permission
from .database import TenantSession
from .dependencies import Principal, get_db, require_location_access, require_permission
from .models import (
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    Client,
    ClientMembership,
    ClientMembershipStatus,
    CommunicationDirection,
    CommunicationMessage,
    CommunicationStatus,
    CommunicationThread,
    CreditLedgerEntry,
    Invoice,
    Location,
    LocationHours,
    MembershipPlan,
    Modality,
    Payment,
    PaymentStatus,
    Refund,
    RefundStatus,
    Resource,
    ResourceOperationTask,
    ResourceStatus,
    ResourceTaskStatus,
    Service,
)
from .schemas import (
    InsightsReportResponse,
    ReportAppointmentSummary,
    ReportClientSummary,
    ReportCommunicationSummary,
    ReportFinancialSummary,
    ReportLocation,
    ReportMembershipSummary,
    ReportModalityPerformance,
    ReportOperationsSummary,
    ReportResourceUtilization,
    ReportTrendPoint,
)

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])

_CANCELED_APPOINTMENT_STATUSES = frozenset(
    {
        AppointmentStatus.CANCELED,
        AppointmentStatus.LATE_CANCELED,
    }
)
_UNRESERVED_APPOINTMENT_STATUSES = frozenset(
    {
        AppointmentStatus.DRAFT,
        AppointmentStatus.CANCELED,
        AppointmentStatus.LATE_CANCELED,
        AppointmentStatus.NO_SHOW,
    }
)
_DELIVERED_COMMUNICATION_STATUSES = frozenset(
    {
        CommunicationStatus.SENT,
        CommunicationStatus.DELIVERED,
    }
)


def _rate(numerator: int, denominator: int) -> float:
    if denominator == 0:
        return 0
    return round((numerator / denominator) * 100, 1)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _window(location: Location, start_date: date, end_date: date) -> tuple[datetime, datetime]:
    location_timezone = ZoneInfo(location.timezone)
    starts_at = datetime.combine(start_date, time.min, tzinfo=location_timezone)
    ends_at = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=location_timezone)
    return starts_at.astimezone(timezone.utc), ends_at.astimezone(timezone.utc)


def _contains(
    value: datetime,
    location_id: str,
    windows: dict[str, tuple[datetime, datetime]],
) -> bool:
    starts_at, ends_at = windows[location_id]
    normalized = _utc(value)
    return starts_at <= normalized < ends_at


def _local_date(value: datetime, location: Location) -> date:
    return _utc(value).astimezone(ZoneInfo(location.timezone)).date()


def _operating_minutes(
    location: Location,
    hours_by_location: dict[str, dict[int, LocationHours]],
    start_date: date,
    end_date: date,
) -> int:
    total = 0
    current = start_date
    location_hours = hours_by_location.get(location.id, {})
    while current <= end_date:
        hours = location_hours.get(current.weekday())
        if hours is not None and not hours.closed:
            opens_at = datetime.combine(current, hours.opens_at)
            closes_at = datetime.combine(current, hours.closes_at)
            total += max(0, int((closes_at - opens_at).total_seconds() // 60))
        current += timedelta(days=1)
    return total


@router.get("/insights", response_model=InsightsReportResponse)
def insights_report(
    principal: Annotated[Principal, Depends(require_permission(Permission.REPORT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    location_id: Annotated[str | None, Query()] = None,
) -> InsightsReportResponse:
    today = datetime.now(timezone.utc).date()
    selected_end = end_date or today
    selected_start = start_date or selected_end - timedelta(days=29)
    if selected_start > selected_end:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="start_date must be on or before end_date",
        )
    if (selected_end - selected_start).days > 365:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Reporting ranges cannot exceed 366 days",
        )

    location_filters = [Location.active.is_(True)]
    if not principal.all_locations:
        location_filters.append(Location.id.in_(principal.location_ids))
    locations = list(
        database.execute(
            select(Location).where(*location_filters).order_by(Location.name)
        ).scalars()
    )
    available_locations = list(locations)
    if location_id is not None:
        require_location_access(principal, location_id)
        locations = [location for location in locations if location.id == location_id]
        if not locations:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Location not found",
            )

    location_ids = [location.id for location in locations]
    location_by_id = {location.id: location for location in locations}
    windows = {
        location.id: _window(location, selected_start, selected_end) for location in locations
    }
    if windows:
        global_start = min(window[0] for window in windows.values())
        global_end = max(window[1] for window in windows.values())
    else:
        global_start = datetime.combine(selected_start, time.min, tzinfo=timezone.utc)
        global_end = datetime.combine(
            selected_end + timedelta(days=1), time.min, tzinfo=timezone.utc
        )

    trend = {
        selected_start + timedelta(days=offset): {
            "appointments": 0,
            "completed": 0,
            "net_revenue_cents": 0,
        }
        for offset in range((selected_end - selected_start).days + 1)
    }

    appointments = (
        list(
            database.execute(
                select(Appointment).where(
                    Appointment.location_id.in_(location_ids),
                    Appointment.starts_at >= global_start,
                    Appointment.starts_at < global_end,
                )
            ).scalars()
        )
        if location_ids
        else []
    )
    appointments = [
        appointment
        for appointment in appointments
        if _contains(appointment.starts_at, appointment.location_id, windows)
    ]
    service_ids = {appointment.service_id for appointment in appointments}
    services = (
        {
            service.id: service
            for service in database.execute(
                select(Service).where(Service.id.in_(service_ids))
            ).scalars()
        }
        if service_ids
        else {}
    )
    modality_ids = {service.modality_id for service in services.values()}
    modalities = (
        {
            modality.id: modality
            for modality in database.execute(
                select(Modality).where(Modality.id.in_(modality_ids))
            ).scalars()
        }
        if modality_ids
        else {}
    )

    completed_appointments = 0
    canceled_appointments = 0
    no_show_appointments = 0
    clients_seen: set[str] = set()
    modality_counts: dict[str, dict[str, int]] = defaultdict(
        lambda: {"appointments": 0, "completed": 0}
    )
    for appointment in appointments:
        report_date = _local_date(appointment.starts_at, location_by_id[appointment.location_id])
        trend[report_date]["appointments"] += 1
        if appointment.status == AppointmentStatus.COMPLETED:
            completed_appointments += 1
            trend[report_date]["completed"] += 1
        if appointment.status in _CANCELED_APPOINTMENT_STATUSES:
            canceled_appointments += 1
        if appointment.status == AppointmentStatus.NO_SHOW:
            no_show_appointments += 1
        if appointment.status == AppointmentStatus.COMPLETED:
            clients_seen.add(appointment.client_id)
        service = services.get(appointment.service_id)
        if service is not None:
            modality_counts[service.modality_id]["appointments"] += 1
            if appointment.status == AppointmentStatus.COMPLETED:
                modality_counts[service.modality_id]["completed"] += 1

    prior_appointments = (
        list(
            database.execute(
                select(Appointment).where(
                    Appointment.client_id.in_(clients_seen),
                    Appointment.location_id.in_(location_ids),
                    Appointment.starts_at < max(window[0] for window in windows.values()),
                    Appointment.status == AppointmentStatus.COMPLETED,
                )
            ).scalars()
        )
        if location_ids and clients_seen
        else []
    )
    prior_clients = {
        appointment.client_id
        for appointment in prior_appointments
        if _utc(appointment.starts_at) < windows[appointment.location_id][0]
    }
    returning_clients = clients_seen & prior_clients
    new_clients = clients_seen - prior_clients

    payment_rows = (
        list(
            database.execute(
                select(Payment, Invoice)
                .join(Invoice, Invoice.id == Payment.invoice_id)
                .where(
                    Invoice.location_id.in_(location_ids),
                    Payment.status == PaymentStatus.SUCCEEDED,
                    Payment.processed_at.is_not(None),
                    Payment.processed_at >= global_start,
                    Payment.processed_at < global_end,
                )
            ).all()
        )
        if location_ids
        else []
    )
    refund_rows = (
        list(
            database.execute(
                select(Refund, Invoice)
                .join(Invoice, Invoice.id == Refund.invoice_id)
                .where(
                    Invoice.location_id.in_(location_ids),
                    Refund.status == RefundStatus.SUCCEEDED,
                    Refund.processed_at.is_not(None),
                    Refund.processed_at >= global_start,
                    Refund.processed_at < global_end,
                )
            ).all()
        )
        if location_ids
        else []
    )
    gross_revenue_cents = 0
    successful_payments = 0
    for payment, invoice in payment_rows:
        assert payment.processed_at is not None
        if not _contains(payment.processed_at, invoice.location_id, windows):
            continue
        successful_payments += 1
        gross_revenue_cents += payment.amount_cents
        report_date = _local_date(payment.processed_at, location_by_id[invoice.location_id])
        trend[report_date]["net_revenue_cents"] += payment.amount_cents
    refunds_cents = 0
    for refund, invoice in refund_rows:
        assert refund.processed_at is not None
        if not _contains(refund.processed_at, invoice.location_id, windows):
            continue
        refunds_cents += refund.amount_cents
        report_date = _local_date(refund.processed_at, location_by_id[invoice.location_id])
        trend[report_date]["net_revenue_cents"] -= refund.amount_cents

    resources = (
        list(
            database.execute(
                select(Resource)
                .where(Resource.location_id.in_(location_ids))
                .order_by(Resource.name)
            ).scalars()
        )
        if location_ids
        else []
    )
    resource_ids = [resource.id for resource in resources]
    reservations = (
        list(
            database.execute(
                select(AppointmentResource, Appointment)
                .join(Appointment, Appointment.id == AppointmentResource.appointment_id)
                .where(
                    AppointmentResource.resource_id.in_(resource_ids),
                    AppointmentResource.reserved_from < global_end,
                    AppointmentResource.reserved_to > global_start,
                    Appointment.status.not_in(_UNRESERVED_APPOINTMENT_STATUSES),
                )
            ).all()
        )
        if resource_ids
        else []
    )
    reserved_minutes: dict[str, int] = defaultdict(int)
    for reservation, appointment in reservations:
        starts_at, ends_at = windows[appointment.location_id]
        reservation_start = max(_utc(reservation.reserved_from), starts_at)
        reservation_end = min(_utc(reservation.reserved_to), ends_at)
        if reservation_end > reservation_start:
            reserved_minutes[reservation.resource_id] += int(
                (reservation_end - reservation_start).total_seconds() // 60
            )

    hours_by_location: dict[str, dict[int, LocationHours]] = defaultdict(dict)
    if location_ids:
        for hours in database.execute(
            select(LocationHours).where(LocationHours.location_id.in_(location_ids))
        ).scalars():
            hours_by_location[hours.location_id][hours.day_of_week] = hours
    available_minutes_by_location = {
        location.id: _operating_minutes(
            location,
            hours_by_location,
            selected_start,
            selected_end,
        )
        for location in locations
    }

    open_task_counts: dict[str, int] = defaultdict(int)
    blocking_tasks = 0
    if resource_ids:
        open_tasks = list(
            database.execute(
                select(ResourceOperationTask).where(
                    ResourceOperationTask.resource_id.in_(resource_ids),
                    ResourceOperationTask.status.in_(
                        (ResourceTaskStatus.OPEN, ResourceTaskStatus.IN_PROGRESS)
                    ),
                )
            ).scalars()
        )
        for task in open_tasks:
            open_task_counts[task.resource_id] += 1
            if task.blocks_booking:
                blocking_tasks += 1

    total_reserved_minutes = sum(reserved_minutes.values())
    total_available_minutes = sum(
        available_minutes_by_location[resource.location_id] for resource in resources
    )
    resource_utilization = [
        ReportResourceUtilization(
            resource_id=resource.id,
            resource_name=resource.name,
            location_id=resource.location_id,
            location_name=location_by_id[resource.location_id].name,
            status=resource.status,
            reserved_minutes=reserved_minutes[resource.id],
            available_minutes=available_minutes_by_location[resource.location_id],
            utilization_rate=_rate(
                reserved_minutes[resource.id],
                available_minutes_by_location[resource.location_id],
            ),
            open_tasks=open_task_counts[resource.id],
        )
        for resource in resources
    ]
    resource_utilization.sort(
        key=lambda item: (item.utilization_rate, item.resource_name),
        reverse=True,
    )

    client_query = select(Client.id)
    if location_id is not None or not principal.all_locations:
        client_query = client_query.where(Client.home_location_id.in_(location_ids))
    filtered_client_ids = set(database.execute(client_query).scalars())
    active_memberships = []
    if filtered_client_ids:
        active_memberships = list(
            database.execute(
                select(ClientMembership, MembershipPlan)
                .join(MembershipPlan, MembershipPlan.id == ClientMembership.plan_id)
                .where(
                    ClientMembership.client_id.in_(filtered_client_ids),
                    ClientMembership.status == ClientMembershipStatus.ACTIVE,
                )
            ).all()
        )
    estimated_monthly_recurring_cents = sum(
        plan.price_cents if plan.billing_interval.value == "monthly" else plan.price_cents // 12
        for _, plan in active_memberships
    )
    outstanding_credits = (
        sum(
            database.execute(
                select(CreditLedgerEntry.amount).where(
                    CreditLedgerEntry.client_id.in_(filtered_client_ids)
                )
            ).scalars()
        )
        if filtered_client_ids
        else 0
    )

    message_rows = (
        list(
            database.execute(
                select(CommunicationMessage, CommunicationThread)
                .join(
                    CommunicationThread,
                    CommunicationThread.id == CommunicationMessage.thread_id,
                )
                .where(
                    CommunicationThread.location_id.in_(location_ids),
                    CommunicationMessage.direction == CommunicationDirection.OUTBOUND,
                    CommunicationMessage.created_at >= global_start,
                    CommunicationMessage.created_at < global_end,
                )
            ).all()
        )
        if location_ids
        else []
    )
    messages = [
        message
        for message, thread in message_rows
        if _contains(message.created_at, thread.location_id, windows)
    ]
    delivered_messages = sum(
        message.status in _DELIVERED_COMMUNICATION_STATUSES for message in messages
    )
    failed_messages = sum(message.status == CommunicationStatus.FAILED for message in messages)

    return InsightsReportResponse(
        start_date=selected_start,
        end_date=selected_end,
        selected_location_id=location_id,
        locations=[
            ReportLocation(id=location.id, name=location.name) for location in available_locations
        ],
        financial=ReportFinancialSummary(
            gross_revenue_cents=gross_revenue_cents,
            refunds_cents=refunds_cents,
            net_revenue_cents=gross_revenue_cents - refunds_cents,
            successful_payments=successful_payments,
        ),
        appointments=ReportAppointmentSummary(
            total=len(appointments),
            completed=completed_appointments,
            canceled=canceled_appointments,
            no_show=no_show_appointments,
            completion_rate=_rate(completed_appointments, len(appointments)),
            utilization_rate=_rate(total_reserved_minutes, total_available_minutes),
        ),
        clients=ReportClientSummary(
            clients_seen=len(clients_seen),
            new_clients=len(new_clients),
            returning_clients=len(returning_clients),
            returning_rate=_rate(len(returning_clients), len(clients_seen)),
        ),
        memberships=ReportMembershipSummary(
            active_memberships=len(active_memberships),
            estimated_monthly_recurring_cents=estimated_monthly_recurring_cents,
            outstanding_credits=outstanding_credits,
        ),
        communications=ReportCommunicationSummary(
            outbound=len(messages),
            delivered=delivered_messages,
            failed=failed_messages,
            delivery_rate=_rate(delivered_messages, len(messages)),
        ),
        operations=ReportOperationsSummary(
            resources=len(resources),
            resources_needing_attention=sum(
                resource.status != ResourceStatus.AVAILABLE for resource in resources
            ),
            open_blocking_tasks=blocking_tasks,
        ),
        trend=[
            ReportTrendPoint(
                date=report_date,
                appointments=values["appointments"],
                completed=values["completed"],
                net_revenue_cents=values["net_revenue_cents"],
            )
            for report_date, values in trend.items()
        ],
        resource_utilization=resource_utilization,
        modality_performance=[
            ReportModalityPerformance(
                modality_id=modality_id,
                modality_name=modalities[modality_id].name,
                accent_color=modalities[modality_id].accent_color,
                appointments=counts["appointments"],
                completed=counts["completed"],
                completion_rate=_rate(counts["completed"], counts["appointments"]),
            )
            for modality_id, counts in sorted(
                modality_counts.items(),
                key=lambda item: item[1]["appointments"],
                reverse=True,
            )
            if modality_id in modalities
        ],
    )
