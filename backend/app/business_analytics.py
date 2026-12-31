"""Read-only, role-scoped business analytics for staff Ask Auvora.

One flexible query (dataset + filters + group by + metrics) answers ad-hoc owner
questions such as "which zip codes send the most leads" without raw SQL.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .authorization import Permission
from .database import TenantSession
from .dependencies import Principal
from .models import (
    Appointment,
    AppointmentResource,
    AppointmentStatus,
    Client,
    ClientFormSubmission,
    ClientMembership,
    ClientMembershipStatus,
    ClientPackage,
    CreditLedgerEntry,
    FormTemplate,
    Invoice,
    InvoiceLine,
    Lead,
    Location,
    MembershipPlan,
    Modality,
    Organization,
    PackageOffer,
    Payment,
    Refund,
    Resource,
    ResourceOperationTask,
    Service,
    UserAccount,
)

MAX_ROWS = 50_000
NOT_RECORDED = "(not recorded)"
BOOLEAN_FIELDS = frozenset(
    {
        "converted",
        "has_email",
        "has_phone",
        "follow_up_overdue",
        "has_active_membership",
        "client_is_member",
        "expired",
        "blocks_booking",
        "overdue",
        "measurement_out_of_range",
    }
)
TIME_FIELDS = ("date", "week", "month", "quarter", "year", "weekday", "hour")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
Row = dict[str, Any]


class AnalyticsFilter(BaseModel):
    field: str
    op: Literal[
        "eq", "ne", "in", "not_in", "contains", "gt", "gte", "lt", "lte", "is_empty", "not_empty"
    ] = "eq"
    value: str | float | bool | list[str] | None = None


class BusinessQuery(BaseModel):
    dataset: Literal[
        "leads",
        "clients",
        "appointments",
        "sales",
        "invoices",
        "payments",
        "refunds",
        "memberships",
        "packages",
        "credits",
        "tasks",
        "form_submissions",
    ]
    start_date: date | None = Field(
        default=None, description="Inclusive, on the dataset's main date (studio timezone)"
    )
    end_date: date | None = Field(default=None, description="Inclusive")
    location_id: str | None = None
    filters: list[AnalyticsFilter] = Field(default_factory=list, max_length=10)
    group_by: list[str] = Field(default_factory=list, max_length=3)
    metrics: list[str] = Field(
        default_factory=lambda: ["count"],
        min_length=1,
        max_length=6,
        description="count, count_distinct:<field>, sum:<field>, avg:<field>, min:<field>, "
        "max:<field>, percent_true:<true/false field> (e.g. percent_true:converted for a "
        "conversion rate)",
    )
    sort_by: str | None = Field(default=None, description="A metric name; defaults to the first")
    ascending: bool = False
    limit: int = Field(default=25, ge=1, le=200)


@dataclass(frozen=True)
class Dataset:
    description: str
    date_basis: str
    permission: Permission
    fields: dict[str, str]
    numeric: frozenset[str]
    loader: Callable[[TenantSession, Principal, _Context], list[Row]]


@dataclass
class _Context:
    start: datetime | None
    end: datetime | None
    start_day: date | None
    end_day: date | None
    location_id: str | None
    organization_tz: ZoneInfo
    locations: dict[str, Location]
    today: date


def _names(db: TenantSession, model: Any) -> dict[str, str]:
    return {row.id: row.name for row in db.execute(select(model.id, model.name))}


def _clients(db: TenantSession) -> dict[str, Client]:
    return {client.id: client for client in db.execute(select(Client)).scalars()}


def _client_fields(client: Client | None, prefix: str = "client_") -> Row:
    if client is None:
        return {f"{prefix}name": "", f"{prefix}postal_code": "", f"{prefix}city": ""}
    return {
        f"{prefix}name": f"{client.first_name} {client.last_name}".strip(),
        f"{prefix}postal_code": client.postal_code,
        f"{prefix}city": client.city,
    }


def _dollars(cents: int | None) -> float:
    return round((cents or 0) / 100, 2)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _within(statement: Any, column: Any, context: _Context, is_date: bool = False) -> Any:
    lower = context.start_day if is_date else context.start
    upper = context.end_day if is_date else context.end
    if lower is not None:
        statement = statement.where(column >= lower)
    if upper is not None:
        statement = statement.where(column <= upper if is_date else column < upper)
    return statement.limit(MAX_ROWS + 1)


def _location_name(context: _Context, location_id: str | None) -> str:
    location = context.locations.get(location_id or "")
    return location.name if location else ""


def _leads(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    rows = []
    for lead in db.execute(_within(select(Lead), Lead.created_at, context)).scalars():
        rows.append(
            {
                "_at": lead.created_at,
                "_location_id": lead.location_id,
                "stage": lead.stage,
                "source": lead.source,
                "interest": lead.interest,
                "postal_code": lead.postal_code,
                "city": lead.city,
                "location": _location_name(context, lead.location_id),
                "converted": lead.converted_client_id is not None,
                "has_email": bool(lead.email),
                "has_phone": bool(lead.phone),
                "hours_to_contact": _hours_between(lead.created_at, lead.last_contacted_at),
                "follow_up_overdue": bool(
                    lead.next_follow_up_on
                    and lead.next_follow_up_on < context.today
                    and lead.stage not in {"won", "lost"}
                ),
                "lead_name": f"{lead.first_name} {lead.last_name}".strip(),
            }
        )
    return rows


def _clients_dataset(db: TenantSession, principal: Principal, context: _Context) -> list[Row]:
    visit_query = select(
        Appointment.client_id, func.count(), func.max(Appointment.starts_at)
    ).where(Appointment.status == AppointmentStatus.COMPLETED)
    spend_query = select(
        Invoice.client_id, func.sum(Invoice.amount_paid_cents - Invoice.amount_refunded_cents)
    )
    if not principal.all_locations:
        allowed = list(principal.location_ids)
        visit_query = visit_query.where(Appointment.location_id.in_(allowed))
        spend_query = spend_query.where(Invoice.location_id.in_(allowed))
    visits: dict[str, tuple[int, datetime | None]] = {
        client_id: (count, last)
        for client_id, count, last in db.execute(visit_query.group_by(Appointment.client_id))
    }
    spend = dict(db.execute(spend_query.group_by(Invoice.client_id)).all())
    members = set(
        db.execute(
            select(ClientMembership.client_id).where(ClientMembership.status == "active")
        ).scalars()
    )
    credits = dict(
        db.execute(
            select(CreditLedgerEntry.client_id, func.sum(CreditLedgerEntry.amount)).group_by(
                CreditLedgerEntry.client_id
            )
        ).all()
    )
    rows = []
    for client in db.execute(_within(select(Client), Client.created_at, context)).scalars():
        count, last = visits.get(client.id, (0, None))
        last_day = last.date() if last else None
        age = None
        if client.date_of_birth:
            born = client.date_of_birth
            age = (
                context.today.year
                - born.year
                - ((context.today.month, context.today.day) < (born.month, born.day))
            )
        rows.append(
            {
                "_at": client.created_at,
                "_location_id": client.home_location_id,
                "_client_id": client.id,
                "_first_name": client.first_name,
                **_client_fields(client, prefix="client_"),
                "status": client.status.value,
                "postal_code": client.postal_code,
                "city": client.city,
                "home_location": _location_name(context, client.home_location_id),
                "age": age,
                "age_group": _age_group(age),
                "has_active_membership": client.id in members,
                "completed_visits": count,
                "last_visit_date": last_day.isoformat() if last_day else "",
                "days_since_last_visit": (context.today - last_day).days if last_day else None,
                "lifetime_spend": _dollars(spend.get(client.id)),
                "credit_balance": int(credits.get(client.id) or 0),
            }
        )
    return rows


def _age_group(age: int | None) -> str:
    if age is None:
        return ""
    for upper, label in ((18, "under 18"), (25, "18-24"), (35, "25-34"), (45, "35-44")):
        if age < upper:
            return label
    return "45-54" if age < 55 else "55-64" if age < 65 else "65+"


def _appointments(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    services = {service.id: service for service in db.execute(select(Service)).scalars()}
    modalities = _names(db, Modality)
    resources = _names(db, Resource)
    clients = _clients(db)
    reserved: dict[str, list[str]] = defaultdict(list)
    for appointment_id, resource_id in db.execute(
        select(AppointmentResource.appointment_id, AppointmentResource.resource_id)
    ):
        reserved[appointment_id].append(resources.get(resource_id, ""))
    staff_names = {
        user.id: user.full_name or user.email for user in db.scalars(select(UserAccount))
    }
    members = set(
        db.scalars(
            select(ClientMembership.client_id).where(
                ClientMembership.status == ClientMembershipStatus.ACTIVE
            )
        )
    )
    rows = []
    statement = _within(select(Appointment), Appointment.starts_at, context)
    for appointment in db.execute(statement).scalars():
        service = services.get(appointment.service_id)
        starts = _aware(appointment.starts_at)
        created = _aware(appointment.created_at)
        ends = _aware(appointment.ends_at)
        rows.append(
            {
                "_at": appointment.starts_at,
                "_location_id": appointment.location_id,
                **_client_fields(clients.get(appointment.client_id)),
                "client_id": appointment.client_id,
                "client_is_member": appointment.client_id in members,
                "staff": staff_names.get(appointment.staff_user_id or "", ""),
                "status": appointment.status.value,
                "booking_source": appointment.source,
                "service": service.name if service else "",
                "modality": modalities.get(service.modality_id, "") if service else "",
                "location": _location_name(context, appointment.location_id),
                "resource": ", ".join(sorted(filter(None, reserved.get(appointment.id, [])))),
                "duration_minutes": int((ends - starts).total_seconds() // 60)
                if starts and ends
                else None,
                "booked_days_ahead": (starts - created).days if starts and created else None,
                "list_price": _dollars(service.price_cents) if service else 0.0,
            }
        )
    return rows


def _invoice_context(db: TenantSession) -> tuple[dict[str, Invoice], dict[str, Client]]:
    invoices = {invoice.id: invoice for invoice in db.execute(select(Invoice)).scalars()}
    return invoices, _clients(db)


def _invoices(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    clients = _clients(db)
    lines: dict[str, list[InvoiceLine]] = defaultdict(list)
    for line in db.execute(select(InvoiceLine)).scalars():
        lines[line.invoice_id].append(line)
    rows = []
    for invoice in db.execute(_within(select(Invoice), Invoice.created_at, context)).scalars():
        items = lines.get(invoice.id, [])
        rows.append(
            {
                "_at": invoice.created_at,
                "_location_id": invoice.location_id,
                **_client_fields(clients.get(invoice.client_id)),
                "client_id": invoice.client_id,
                "status": invoice.status.value,
                "location": _location_name(context, invoice.location_id),
                "items": ", ".join(line.description for line in items),
                "item_type": ", ".join(sorted({line.item_type.value for line in items})),
                "total": _dollars(invoice.total_cents),
                "paid": _dollars(invoice.amount_paid_cents),
                "refunded": _dollars(invoice.amount_refunded_cents),
                "net_revenue": _dollars(invoice.amount_paid_cents - invoice.amount_refunded_cents),
                "outstanding": _dollars(
                    max(invoice.total_cents - invoice.amount_paid_cents, 0)
                    if invoice.status.value == "open"
                    else 0
                ),
            }
        )
    return rows


def _sales(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    clients = _clients(db)
    modalities = _names(db, Modality)
    statement = _within(
        select(InvoiceLine, Invoice).join(Invoice, Invoice.id == InvoiceLine.invoice_id),
        Invoice.created_at,
        context,
    )
    first_purchase: dict[tuple[str, str], datetime] = {}
    for client_id, plan_id, offer_id, product_id, created_at in db.execute(
        select(
            Invoice.client_id,
            InvoiceLine.membership_plan_id,
            InvoiceLine.package_offer_id,
            InvoiceLine.product_offer_id,
            func.min(Invoice.created_at),
        )
        .join(Invoice, Invoice.id == InvoiceLine.invoice_id)
        .group_by(
            Invoice.client_id,
            InvoiceLine.membership_plan_id,
            InvoiceLine.package_offer_id,
            InvoiceLine.product_offer_id,
        )
    ).all():
        first_at = _aware(created_at)
        if first_at is not None:
            first_purchase[(client_id, plan_id or offer_id or product_id or "")] = first_at
    rows = []
    for line, invoice in db.execute(statement).all():
        item_id = line.membership_plan_id or line.package_offer_id or line.product_offer_id or ""
        first = first_purchase.get((invoice.client_id, item_id))
        bought_at = _aware(invoice.created_at)
        if first is None or bought_at is None or bought_at <= first:
            purchase_kind = "new"
        else:
            purchase_kind = "renewal" if line.membership_plan_id else "repeat"
        rows.append(
            {
                "_at": invoice.created_at,
                "_location_id": invoice.location_id,
                **_client_fields(clients.get(invoice.client_id)),
                "client_id": invoice.client_id,
                "item": line.description,
                "purchase_kind": purchase_kind,
                "item_type": line.item_type.value,
                "modality": modalities.get(line.modality_id or "", ""),
                "billing_interval": line.billing_interval or "",
                "invoice_status": invoice.status.value,
                "location": _location_name(context, invoice.location_id),
                "quantity": line.quantity,
                "line_total": _dollars(line.line_total_cents),
                "discount": _dollars(invoice.discount_cents),
                "sales_tax": _dollars(invoice.tax_cents),
                "included_credits": line.included_credits * line.quantity,
            }
        )
    return rows


def _payments(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    invoices, clients = _invoice_context(db)
    rows = []
    for payment in db.execute(
        _within(select(Payment), func.coalesce(Payment.processed_at, Payment.created_at), context)
    ).scalars():
        invoice = invoices.get(payment.invoice_id)
        rows.append(
            {
                "_at": payment.processed_at or payment.created_at,
                "_location_id": invoice.location_id if invoice else None,
                **_client_fields(clients.get(invoice.client_id) if invoice else None),
                "status": payment.status.value,
                "provider": payment.provider.value,
                "location": _location_name(context, invoice.location_id if invoice else None),
                "amount": _dollars(payment.amount_cents),
                "failure_message": payment.failure_message,
            }
        )
    return rows


def _refunds(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    invoices, clients = _invoice_context(db)
    rows = []
    for refund in db.execute(
        _within(select(Refund), func.coalesce(Refund.processed_at, Refund.created_at), context)
    ).scalars():
        invoice = invoices.get(refund.invoice_id)
        rows.append(
            {
                "_at": refund.processed_at or refund.created_at,
                "_location_id": invoice.location_id if invoice else None,
                **_client_fields(clients.get(invoice.client_id) if invoice else None),
                "status": refund.status.value,
                "reason": refund.reason,
                "location": _location_name(context, invoice.location_id if invoice else None),
                "amount": _dollars(refund.amount_cents),
            }
        )
    return rows


def _memberships(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    plans = {plan.id: plan for plan in db.execute(select(MembershipPlan)).scalars()}
    clients = _clients(db)
    statement = _within(select(ClientMembership), ClientMembership.starts_on, context, is_date=True)
    rows = []
    for membership in db.execute(statement).scalars():
        plan = plans.get(membership.plan_id)
        client = clients.get(membership.client_id)
        ended = membership.ends_on or context.today
        rows.append(
            {
                "_at": datetime.combine(membership.starts_on, time(12)),
                "_location_id": client.home_location_id if client else None,
                **_client_fields(client),
                "client_id": membership.client_id,
                "plan": plan.name if plan else "",
                "status": membership.status.value,
                "status_reason": membership.status_reason,
                "billing_interval": plan.billing_interval.value if plan else "",
                "price": _dollars(plan.price_cents) if plan else 0.0,
                "renews_on": membership.renews_on.isoformat() if membership.renews_on else "",
                "ends_on": membership.ends_on.isoformat() if membership.ends_on else "",
                "tenure_days": max((ended - membership.starts_on).days, 0),
            }
        )
    return rows


def _packages(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    offers = {offer.id: offer for offer in db.execute(select(PackageOffer)).scalars()}
    clients = _clients(db)
    now = datetime.now(timezone.utc)
    rows = []
    statement = _within(select(ClientPackage), ClientPackage.issued_at, context)
    for package in db.execute(statement).scalars():
        offer = offers.get(package.package_offer_id)
        client = clients.get(package.client_id)
        expires = _aware(package.expires_at)
        rows.append(
            {
                "_at": package.issued_at,
                "_location_id": client.home_location_id if client else None,
                **_client_fields(client),
                "client_id": package.client_id,
                "package": offer.name if offer else "",
                "price": _dollars(offer.price_cents) if offer else 0.0,
                "credits_granted": package.credits_granted,
                "expired": bool(expires and expires < now),
                "expires_on": expires.date().isoformat() if expires else "",
            }
        )
    return rows


def _credits(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    clients = _clients(db)
    modalities = _names(db, Modality)
    rows = []
    statement = _within(select(CreditLedgerEntry), CreditLedgerEntry.created_at, context)
    for entry in db.execute(statement).scalars():
        client = clients.get(entry.client_id)
        rows.append(
            {
                "_at": entry.created_at,
                "_location_id": client.home_location_id if client else None,
                **_client_fields(client),
                "client_id": entry.client_id,
                "entry_type": entry.entry_type.value,
                "modality": modalities.get(entry.modality_id or "", ""),
                "reason": entry.reason,
                "amount": entry.amount,
            }
        )
    return rows


def _tasks(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    resources = _names(db, Resource)
    now = datetime.now(timezone.utc)
    rows = []
    statement = _within(select(ResourceOperationTask), ResourceOperationTask.created_at, context)
    for task in db.execute(statement).scalars():
        due = _aware(task.due_at)
        started = _aware(task.started_at) or _aware(task.created_at)
        completed = _aware(task.completed_at)
        value = task.measurement_value
        rows.append(
            {
                "_at": task.created_at,
                "_location_id": task.location_id,
                "task_type": task.task_type.value,
                "status": task.status.value,
                "priority": task.priority.value,
                "resource": resources.get(task.resource_id, ""),
                "location": _location_name(context, task.location_id),
                "title": task.title,
                "blocks_booking": task.blocks_booking,
                "overdue": bool(
                    due and due < now and completed is None and task.status.value != "canceled"
                ),
                "minutes_to_complete": int((completed - started).total_seconds() // 60)
                if completed and started
                else None,
                "measurement_out_of_range": value is not None
                and (
                    (task.acceptable_min is not None and value < task.acceptable_min)
                    or (task.acceptable_max is not None and value > task.acceptable_max)
                ),
            }
        )
    return rows


def _forms(db: TenantSession, _principal: Principal, context: _Context) -> list[Row]:
    templates = _names(db, FormTemplate)
    clients = _clients(db)
    rows = []
    statement = _within(select(ClientFormSubmission), ClientFormSubmission.submitted_at, context)
    for submission in db.execute(statement).scalars():
        client = clients.get(submission.client_id)
        rows.append(
            {
                "_at": submission.submitted_at,
                "_location_id": client.home_location_id if client else None,
                **_client_fields(client),
                "form": templates.get(submission.template_id, ""),
                "status": submission.status.value,
            }
        )
    return rows


CLIENT_FIELDS = {
    "client_name": "client's full name",
    "client_postal_code": "client's zip code",
    "client_city": "client's city",
}


def _dataset(
    description: str,
    date_basis: str,
    permission: Permission,
    loader: Callable[[TenantSession, Principal, _Context], list[Row]],
    fields: dict[str, str],
    numeric: Iterable[str] = (),
) -> Dataset:
    return Dataset(description, date_basis, permission, fields, frozenset(numeric), loader)


DATASETS: dict[str, Dataset] = {
    "leads": _dataset(
        "prospects",
        "created",
        Permission.CLIENT_READ,
        _leads,
        {
            "stage": "new, contacted, trial_booked, won, lost",
            "source": "walk_in, website, phone, referral, social, event, other",
            "interest": "what they asked about",
            "postal_code": "zip code",
            "city": "city",
            "location": "location name",
            "converted": "true once the lead became a client",
            "has_email": "bool",
            "has_phone": "bool",
            "follow_up_overdue": "bool",
            "hours_to_contact": "hours from lead created to latest contact; average it over all "
            "leads (new ones are not contacted yet)",
            "lead_name": "name",
        },
        ("hours_to_contact",),
    ),
    "clients": _dataset(
        "client profiles with lifetime stats",
        "joined",
        Permission.CLIENT_READ,
        _clients_dataset,
        {
            **CLIENT_FIELDS,
            "status": "client status",
            "postal_code": "zip code",
            "city": "city",
            "home_location": "location name",
            "age": "years",
            "age_group": "age bracket",
            "has_active_membership": "bool",
            "completed_visits": "number of completed visits",
            "last_visit_date": "YYYY-MM-DD",
            "days_since_last_visit": "days",
            "lifetime_spend": "dollars paid minus refunds",
            "credit_balance": "credits available",
        },
        ("age", "completed_visits", "days_since_last_visit", "lifetime_spend", "credit_balance"),
    ),
    "appointments": _dataset(
        "booked sessions",
        "session start",
        Permission.APPOINTMENT_READ,
        _appointments,
        {
            **CLIENT_FIELDS,
            "client_id": "id",
            "status": "held, confirmed, checked_in, completed, canceled, late_canceled, ...",
            "booking_source": "how it was booked",
            "service": "service name",
            "modality": "float, sauna, cold plunge, ...",
            "location": "location name",
            "resource": "room or equipment",
            "duration_minutes": "minutes",
            "booked_days_ahead": "days between booking and session",
            "client_is_member": "true if the client has an active membership now",
            "staff": "team member who ran the session (empty if not assigned)",
            "list_price": "service price in dollars",
        },
        ("duration_minutes", "booked_days_ahead", "list_price"),
    ),
    "sales": _dataset(
        "invoice line items: memberships, packages and products sold",
        "invoice created",
        Permission.COMMERCE_READ,
        _sales,
        {
            **CLIENT_FIELDS,
            "client_id": "id",
            "item": "plan, package or product name",
            "item_type": "membership, package or product (retail, add-ons, single sessions)",
            "modality": "modality",
            "billing_interval": "for memberships",
            "invoice_status": "open, paid, void, ...",
            "location": "location name",
            "quantity": "units",
            "line_total": "dollars",
            "purchase_kind": "new (first purchase), renewal (membership) or repeat",
            "discount": "whole-invoice discount dollars (repeated on each line)",
            "sales_tax": "whole-invoice sales tax dollars (repeated on each line)",
            "included_credits": "credits sold",
        },
        ("quantity", "line_total", "included_credits"),
    ),
    "invoices": _dataset(
        "invoices and revenue",
        "invoice created",
        Permission.COMMERCE_READ,
        _invoices,
        {
            **CLIENT_FIELDS,
            "client_id": "id",
            "status": "open, paid, void, ...",
            "location": "location name",
            "items": "line descriptions",
            "item_type": "membership/package",
            "total": "dollars",
            "paid": "dollars",
            "refunded": "dollars",
            "net_revenue": "paid minus refunded, dollars",
            "outstanding": "unpaid balance on open invoices, dollars",
        },
        ("total", "paid", "refunded", "net_revenue", "outstanding"),
    ),
    "payments": _dataset(
        "card and other payments",
        "processed",
        Permission.COMMERCE_READ,
        _payments,
        {
            **CLIENT_FIELDS,
            "status": "payment status",
            "provider": "payment provider",
            "location": "location name",
            "amount": "dollars",
            "failure_message": "why it failed",
        },
        ("amount",),
    ),
    "refunds": _dataset(
        "refunds",
        "processed",
        Permission.COMMERCE_READ,
        _refunds,
        {
            **CLIENT_FIELDS,
            "status": "refund status",
            "reason": "reason given",
            "location": "location name",
            "amount": "dollars",
        },
        ("amount",),
    ),
    "memberships": _dataset(
        "client memberships (active, paused, canceled)",
        "membership start",
        Permission.COMMERCE_READ,
        _memberships,
        {
            **CLIENT_FIELDS,
            "client_id": "id",
            "plan": "plan name",
            "status": "membership status",
            "status_reason": "why paused/canceled",
            "billing_interval": "interval",
            "price": "plan price in dollars",
            "renews_on": "YYYY-MM-DD",
            "ends_on": "YYYY-MM-DD",
            "tenure_days": "days active so far",
        },
        ("price", "tenure_days"),
    ),
    "packages": _dataset(
        "prepaid packages issued to clients",
        "issued",
        Permission.COMMERCE_READ,
        _packages,
        {
            **CLIENT_FIELDS,
            "client_id": "id",
            "package": "package name",
            "price": "dollars",
            "credits_granted": "credits",
            "expired": "bool",
            "expires_on": "YYYY-MM-DD",
        },
        ("price", "credits_granted"),
    ),
    "credits": _dataset(
        "credit ledger entries (grants, usage, adjustments)",
        "entry created",
        Permission.COMMERCE_READ,
        _credits,
        {
            **CLIENT_FIELDS,
            "client_id": "id",
            "entry_type": "grant, debit, adjustment, ...",
            "modality": "modality",
            "reason": "reason",
            "amount": "credits (+ added, - used)",
        },
        ("amount",),
    ),
    "tasks": _dataset(
        "cleaning, maintenance and turnaround tasks",
        "task created",
        Permission.RESOURCE_READ,
        _tasks,
        {
            "task_type": "type",
            "status": "status",
            "priority": "priority",
            "resource": "room or equipment",
            "location": "location name",
            "title": "title",
            "blocks_booking": "bool",
            "overdue": "bool",
            "minutes_to_complete": "minutes",
            "measurement_out_of_range": "bool",
        },
        ("minutes_to_complete",),
    ),
    "form_submissions": _dataset(
        "waivers and intake forms",
        "submitted",
        Permission.FORM_READ,
        _forms,
        {**CLIENT_FIELDS, "form": "form name", "status": "submission status"},
    ),
}


def describe_datasets() -> str:
    parts = []
    for name, dataset in DATASETS.items():
        parts.append(
            f"{name} ({dataset.description}; dates = {dataset.date_basis}): "
            + ", ".join(dataset.fields)
        )
    return "; ".join(parts)


def _hours_between(start: datetime | None, end: datetime | None) -> float | None:
    first, last = _aware(start), _aware(end)
    if first is None or last is None:
        return None
    return round((last - first).total_seconds() / 3600, 1)


def _local(value: datetime, tz: ZoneInfo) -> datetime:
    aware = _aware(value)
    assert aware is not None
    return aware.astimezone(tz)


def _with_time_fields(row: Row, context: _Context) -> Row:
    location = context.locations.get(row.get("_location_id") or "")
    tz = ZoneInfo(location.timezone) if location else context.organization_tz
    local = _local(row["_at"], tz)
    day = local.date()
    row["date"] = day.isoformat()
    row["week"] = (day - timedelta(days=day.weekday())).isoformat()
    row["month"] = f"{day.year}-{day.month:02d}"
    row["quarter"] = f"{day.year}-Q{(day.month - 1) // 3 + 1}"
    row["year"] = str(day.year)
    row["weekday"] = WEEKDAYS[day.weekday()]
    row["hour"] = f"{local.hour:02d}:00"
    return row


def _number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "" if value is None else str(value).strip().lower()


def _same(left: Any, right: Any) -> bool:
    left_number, right_number = _number(left), _number(right)
    numeric_field = isinstance(left, int | float) and not isinstance(left, bool)
    if numeric_field and left_number is not None and right_number is not None:
        return left_number == right_number
    return _text(left) == _text(right)


def _matches(row: Row, item: AnalyticsFilter) -> bool:
    actual = row.get(item.field)
    if item.op == "is_empty":
        return actual in (None, "")
    if item.op == "not_empty":
        return actual not in (None, "")
    if item.op in {"in", "not_in"}:
        values = item.value if isinstance(item.value, list) else [item.value]
        found = any(_same(actual, value) for value in values)
        return found if item.op == "in" else not found
    if item.op == "contains":
        return _text(item.value) in _text(actual)
    if item.op in {"gt", "gte", "lt", "lte"}:
        left, right = _number(actual), _number(item.value)
        if left is None or right is None:
            left_text, right_text = _text(actual), _text(item.value)
            if not left_text or not right_text:
                return False
            return {
                "gt": left_text > right_text,
                "gte": left_text >= right_text,
                "lt": left_text < right_text,
                "lte": left_text <= right_text,
            }[item.op]
        return {"gt": left > right, "gte": left >= right, "lt": left < right, "lte": left <= right}[
            item.op
        ]
    equal = _same(actual, item.value)
    return equal if item.op == "eq" else not equal


def _parse_metric(metric: str, dataset: Dataset, fields: set[str]) -> tuple[str, str | None]:
    if metric == "count":
        return "count", None
    kind, _, field = metric.partition(":")
    if kind not in {"count_distinct", "sum", "avg", "min", "max", "percent_true"} or (
        field not in fields
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Unknown metric {metric!r}; use count, count_distinct:<field>, or "
            f"sum/avg/min/max:<numeric field>. Numeric fields: {sorted(dataset.numeric)}",
        )
    if kind == "percent_true" and field not in BOOLEAN_FIELDS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"{field!r} is not a true/false field; use one of "
            f"{sorted(BOOLEAN_FIELDS & set(dataset.fields))}",
        )
    if kind not in {"count_distinct", "percent_true"} and field not in dataset.numeric:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"{field!r} is not numeric; numeric fields: {sorted(dataset.numeric)}",
        )
    return kind, field


def _aggregate(rows: list[Row], kind: str, field: str | None) -> float | int | None:
    if kind == "count":
        return len(rows)
    if kind == "percent_true":
        if not rows:
            return None
        return round(100 * sum(1 for row in rows if row.get(field or "") is True) / len(rows), 1)
    if kind == "count_distinct":
        return len({_text(row.get(field or "")) for row in rows} - {""})
    values = [number for row in rows if (number := _number(row.get(field or ""))) is not None]
    if not values:
        return None
    if kind == "sum":
        return round(sum(values), 2)
    if kind == "avg":
        return round(sum(values) / len(values), 2)
    return min(values) if kind == "min" else max(values)


def load_rows(
    db: TenantSession,
    principal: Principal,
    dataset_name: str,
    start_date: date | None = None,
    end_date: date | None = None,
    location_id: str | None = None,
) -> tuple[list[Row], bool]:
    """Rows of one dataset, limited to the caller's permission and locations."""
    dataset = DATASETS[dataset_name]
    if not principal.has_permission(dataset.permission):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Role lacks {dataset.permission.value}")
    if location_id is not None and not principal.can_access_location(location_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Location is outside your access")
    organization = db.get(Organization, principal.organization_id)
    organization_tz = ZoneInfo(organization.timezone if organization else "UTC")
    locations = {location.id: location for location in db.execute(select(Location)).scalars()}
    start = (
        datetime.combine(start_date, time.min, organization_tz).astimezone(timezone.utc)
        if start_date
        else None
    )
    end = (
        datetime.combine(end_date + timedelta(days=1), time.min, organization_tz).astimezone(
            timezone.utc
        )
        if end_date
        else None
    )
    context = _Context(
        start=start,
        end=end,
        start_day=start_date,
        end_day=end_date,
        location_id=location_id,
        organization_tz=organization_tz,
        locations=locations,
        today=datetime.now(organization_tz).date(),
    )
    rows = dataset.loader(db, principal, context)
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    rows = [
        _with_time_fields(row, context)
        for row in rows
        if (location_id is None or row.get("_location_id") == location_id)
        and (
            principal.all_locations
            or (
                row.get("_location_id") is not None
                and principal.can_access_location(row["_location_id"])
            )
        )
    ]
    return rows, truncated


def run_business_query(db: TenantSession, principal: Principal, args: BusinessQuery) -> object:
    dataset = DATASETS[args.dataset]
    if not principal.has_permission(dataset.permission):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Role lacks {dataset.permission.value}")
    if args.location_id is not None and not principal.can_access_location(args.location_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Location is outside your access")
    if args.start_date and args.end_date and args.start_date > args.end_date:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "start_date is after end_date")
    fields = set(dataset.fields) | set(TIME_FIELDS)
    unknown = [
        name
        for name in [*args.group_by, *(item.field for item in args.filters)]
        if name not in fields
    ]
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Unknown field(s) {unknown} for {args.dataset}; available: {sorted(fields)}",
        )
    metrics = [(metric, *_parse_metric(metric, dataset, fields)) for metric in args.metrics]
    sort_by = args.sort_by or args.metrics[0]
    if sort_by not in args.metrics and sort_by not in args.group_by:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "sort_by must be one of the metrics or group_by"
        )

    rows, truncated = load_rows(
        db, principal, args.dataset, args.start_date, args.end_date, args.location_id
    )
    rows = [row for row in rows if all(_matches(row, item) for item in args.filters)]

    groups: dict[tuple[str, ...], list[Row]] = defaultdict(list)
    for row in rows:
        key = tuple(
            (str(row.get(name)) if row.get(name) not in (None, "") else NOT_RECORDED)
            if not isinstance(row.get(name), bool)
            else _text(row.get(name))
            for name in args.group_by
        )
        groups[key].append(row)
    if not args.group_by:
        groups = {(): rows}

    results = []
    for key, members in groups.items():
        entry: Row = dict(zip(args.group_by, key, strict=True))
        for metric, kind, field in metrics:
            entry[metric] = _aggregate(members, kind, field)
        if args.group_by and "count" in args.metrics and rows:
            entry["percent_of_records"] = round(100 * len(members) / len(rows), 1)
        results.append(entry)

    def sort_key(entry: Row) -> tuple[int, float, str]:
        value = entry.get(sort_by)
        number = _number(value)
        if number is not None:
            return (1, number, "")
        return (0, 0.0, str(value) if value is not None else "")

    results.sort(key=sort_key, reverse=not args.ascending)
    results.sort(key=lambda entry: entry.get(sort_by) is None)
    response: Row = {
        "dataset": args.dataset,
        "date_basis": dataset.date_basis,
        "matched_records": len(rows),
        "groups": len(results),
        "rows": results[: args.limit],
    }
    if len(results) > args.limit:
        response["note"] = f"Showing top {args.limit} of {len(results)} groups."
    hints = []
    if not args.group_by and rows:
        hints.append(
            "This is one total for all matched records; to rank or list them, add group_by "
            "(e.g. client_name, service, source)."
        )
    for metric, _kind, field in metrics:
        if field and rows and all(entry.get(metric) is None for entry in results):
            hints.append(
                f"No {field} values in the {len(rows)} matched records; check whether the "
                "filters exclude the records that have it."
            )
    if hints:
        response["hint"] = " ".join(hints)
    if truncated:
        response["warning"] = f"Only the first {MAX_ROWS} records were analyzed; narrow the dates."
    empty = [
        name for name in args.group_by if any(entry.get(name) == NOT_RECORDED for entry in results)
    ]
    if empty:
        response["missing_data"] = (
            f"Some records have no {', '.join(empty)} recorded; they are grouped as "
            f"{NOT_RECORDED!r}."
        )
    return response
