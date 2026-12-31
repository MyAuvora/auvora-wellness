"""Staff pay and commission estimates for a pay period."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .audit import record_audit_event
from .authorization import Permission
from .database import TenantSession
from .dependencies import Principal, get_db, require_permission
from .models import (
    Appointment,
    AppointmentStatus,
    Invoice,
    Location,
    OrganizationMembership,
    OrganizationRole,
    Payment,
    PaymentStatus,
    Refund,
    RefundStatus,
    StaffPayRate,
    UserAccount,
    generate_id,
)

router = APIRouter(prefix="/api/v1/staff-pay", tags=["staff-pay"])

MAX_PERIOD_DAYS = 366
MAX_RATE_CENTS = 100_000
NOTE = (
    "Estimate before taxes, tips and overtime. Hourly pay counts time in completed sessions; "
    "commission is a share of payments collected on sales each person rang up, minus "
    "refunds, counted in the period the money moved. Pay uses each person's current rates."
)
LOCATION_NOTE = (
    "Only sessions and sales at your assigned locations are counted, so pay for people "
    "who also work elsewhere is partial."
)


class StaffPayRow(BaseModel):
    user_id: str
    name: str
    role: OrganizationRole
    sessions: int
    hours: float
    sales_cents: int
    hourly_rate_cents: int
    session_rate_cents: int
    commission_percent: float
    hourly_pay_cents: int
    session_pay_cents: int
    commission_cents: int
    total_pay_cents: int
    can_edit_rate: bool = True


class StaffPayReport(BaseModel):
    start_date: date
    end_date: date
    staff: list[StaffPayRow]
    total_sessions: int
    total_hours: float
    total_pay_cents: int
    note: str = NOTE


class StaffPayRateUpdate(BaseModel):
    hourly_rate_cents: int | None = Field(default=None, ge=0, le=MAX_RATE_CENTS)
    session_rate_cents: int | None = Field(default=None, ge=0, le=MAX_RATE_CENTS)
    commission_percent: float | None = Field(default=None, ge=0, le=100)


def _zones(database: TenantSession) -> dict[str, ZoneInfo]:
    return {
        location.id: ZoneInfo(location.timezone)
        for location in database.scalars(select(Location).order_by(Location.created_at))
    }


def _local_date(value: datetime, zone: ZoneInfo) -> date:
    aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return aware.astimezone(zone).date()


def default_period(database: TenantSession) -> tuple[date, date]:
    zones = list(_zones(database).values())
    today = datetime.now(zones[0] if zones else timezone.utc).date()
    return today.replace(day=1), today


def build_report(
    database: TenantSession,
    start_date: date | None = None,
    end_date: date | None = None,
    location_ids: tuple[str, ...] | None = None,
    viewer_role: OrganizationRole = OrganizationRole.OWNER,
) -> StaffPayReport:
    """Pay estimate; `location_ids` limits activity to those locations (None = all)."""
    default_start, default_end = default_period(database)
    end = end_date or default_end
    start = start_date or (default_start if end_date is None else end.replace(day=1))
    if end < start:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "End date is before start")
    if (end - start).days >= MAX_PERIOD_DAYS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose a period up to a year")
    zones = _zones(database)
    fallback = next(iter(zones.values()), ZoneInfo("UTC"))
    window_start = datetime.combine(start - timedelta(days=1), datetime.min.time(), timezone.utc)
    window_end = datetime.combine(end + timedelta(days=2), datetime.min.time(), timezone.utc)

    sessions: dict[str, int] = defaultdict(int)
    minutes: dict[str, float] = defaultdict(float)
    for appointment in database.scalars(
        select(Appointment).where(
            Appointment.staff_user_id.is_not(None),
            Appointment.status == AppointmentStatus.COMPLETED,
            Appointment.starts_at >= window_start,
            Appointment.starts_at < window_end,
            *([Appointment.location_id.in_(location_ids)] if location_ids is not None else []),
        )
    ):
        zone = zones.get(appointment.location_id, fallback)
        if not start <= _local_date(appointment.starts_at, zone) <= end:
            continue
        staff_id = appointment.staff_user_id or ""
        sessions[staff_id] += 1
        minutes[staff_id] += (appointment.ends_at - appointment.starts_at).total_seconds() / 60

    sales: dict[str, int] = defaultdict(int)
    paid_at = func.coalesce(Payment.processed_at, Payment.created_at)
    refunded_at = func.coalesce(Refund.processed_at, Refund.created_at)
    money_moves = (
        select(Invoice.created_by_user_id, Invoice.location_id, paid_at, Payment.amount_cents)
        .join(Invoice, Invoice.id == Payment.invoice_id)
        .where(
            Invoice.created_by_user_id.is_not(None),
            *([Invoice.location_id.in_(location_ids)] if location_ids is not None else []),
            Payment.status == PaymentStatus.SUCCEEDED,
            paid_at >= window_start,
            paid_at < window_end,
        )
        .union_all(
            select(
                Invoice.created_by_user_id,
                Invoice.location_id,
                refunded_at,
                -Refund.amount_cents,
            )
            .join(Invoice, Invoice.id == Refund.invoice_id)
            .where(
                Invoice.created_by_user_id.is_not(None),
                *([Invoice.location_id.in_(location_ids)] if location_ids is not None else []),
                Refund.status == RefundStatus.SUCCEEDED,
                refunded_at >= window_start,
                refunded_at < window_end,
            )
        )
    )
    for seller, location_id, moved_at, amount in database.execute(money_moves):
        moved = moved_at if moved_at.tzinfo else moved_at.replace(tzinfo=timezone.utc)
        if start <= _local_date(moved, zones.get(location_id, fallback)) <= end:
            sales[seller or ""] += amount

    rates = {rate.user_id: rate for rate in database.scalars(select(StaffPayRate))}
    members = database.execute(
        select(OrganizationMembership, UserAccount)
        .join(UserAccount, UserAccount.id == OrganizationMembership.user_id)
        .where(OrganizationMembership.role != OrganizationRole.CLIENT)
    ).all()
    rows: list[StaffPayRow] = []
    for membership, user in members:
        rate = rates.get(user.id)
        active = sessions[user.id] or sales[user.id]
        if not membership.active and not active:
            continue
        hourly = rate.hourly_rate_cents if rate else 0
        per_session = rate.session_rate_cents if rate else 0
        bps = rate.commission_bps if rate else 0
        hours = round(minutes[user.id] / 60, 2)
        hourly_pay = round(minutes[user.id] * hourly / 60)
        session_pay = sessions[user.id] * per_session
        commission = round(sales[user.id] * bps / 10_000)
        rows.append(
            StaffPayRow(
                user_id=user.id,
                name=user.full_name or user.email,
                role=membership.role,
                sessions=sessions[user.id],
                hours=hours,
                sales_cents=sales[user.id],
                hourly_rate_cents=hourly,
                session_rate_cents=per_session,
                commission_percent=bps / 100,
                hourly_pay_cents=hourly_pay,
                session_pay_cents=session_pay,
                commission_cents=commission,
                total_pay_cents=hourly_pay + session_pay + commission,
                can_edit_rate=viewer_role == OrganizationRole.OWNER
                or membership.role != OrganizationRole.OWNER,
            )
        )
    rows.sort(key=lambda row: (-row.total_pay_cents, -row.sessions, row.name.lower()))
    return StaffPayReport(
        start_date=start,
        end_date=end,
        staff=rows,
        total_sessions=sum(row.sessions for row in rows),
        total_hours=round(sum(row.hours for row in rows), 2),
        total_pay_cents=sum(row.total_pay_cents for row in rows),
        note=NOTE if location_ids is None else f"{NOTE} {LOCATION_NOTE}",
    )


def staff_name(database: TenantSession, user_id: str) -> str | None:
    row = database.execute(
        select(UserAccount.full_name, UserAccount.email)
        .join(OrganizationMembership, OrganizationMembership.user_id == UserAccount.id)
        .where(UserAccount.id == user_id, OrganizationMembership.role != OrganizationRole.CLIENT)
    ).first()
    return (row[0] or row[1]) if row else None


def set_rate(
    database: TenantSession, principal: Principal, user_id: str, update: StaffPayRateUpdate
) -> StaffPayRate:
    membership = database.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.role != OrganizationRole.CLIENT,
        )
    )
    if membership is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Team member not found")
    if membership.role == OrganizationRole.OWNER and principal.role != OrganizationRole.OWNER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can change an owner's pay")
    rate = database.scalar(select(StaffPayRate).where(StaffPayRate.user_id == user_id))
    if rate is None:
        rate = StaffPayRate(
            id=generate_id("payrate"),
            organization_id=principal.organization_id,
            user_id=user_id,
            hourly_rate_cents=0,
            session_rate_cents=0,
            commission_bps=0,
        )
        database.add(rate)
    if update.hourly_rate_cents is not None:
        rate.hourly_rate_cents = update.hourly_rate_cents
    if update.session_rate_cents is not None:
        rate.session_rate_cents = update.session_rate_cents
    if update.commission_percent is not None:
        rate.commission_bps = round(update.commission_percent * 100)
    rate.updated_by_user_id = principal.user_id
    database.flush()
    record_audit_event(
        database,
        principal,
        action="staff_pay_rate.updated",
        entity_type="staff_pay_rate",
        entity_id=rate.id,
        detail={
            "user_id": user_id,
            "hourly_rate_cents": rate.hourly_rate_cents,
            "session_rate_cents": rate.session_rate_cents,
            "commission_bps": rate.commission_bps,
        },
    )
    return rate


@router.get("", response_model=StaffPayReport)
def staff_pay_report(
    principal: Annotated[Principal, Depends(require_permission(Permission.STAFF_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
) -> StaffPayReport:
    return build_report(
        database, start_date, end_date, visible_locations(principal), principal.role
    )


def visible_locations(principal: Principal) -> tuple[str, ...] | None:
    return None if principal.all_locations else principal.location_ids


@router.put("/rates/{user_id}", status_code=204)
def update_staff_pay_rate(
    user_id: str,
    update: StaffPayRateUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.STAFF_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> None:
    set_rate(database, principal, user_id, update)
    database.commit()
