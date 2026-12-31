"""Ask Auvora for clients: a personal assistant inside the client portal.

Every tool is bound to the signed-in client and calls the same client-portal
functions the portal UI uses, so clients can only see and change their own
account. Bookings and cancellations wait for the client to click Confirm.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema
from sqlalchemy import select

from . import client_portal
from .assistant import (
    MAX_LIST_ITEMS,
    AssistantTool,
    NoArguments,
    OpenAIChatClient,
    RecordReferences,
    _always,
    _aware,
    confirm,
    converse,
    get_assistant_client,
)
from .authorization import Permission
from .availability import list_public_availability
from .database import TenantSession
from .dependencies import Principal, get_db
from .models import (
    Appointment,
    AppointmentStatus,
    Client,
    InvoiceItemType,
    Location,
    LocationHours,
    Modality,
    Organization,
    Service,
)
from .schemas import (
    AssistantAction,
    AssistantChatRequest,
    AssistantChatResponse,
    AssistantConfirmRequest,
    ClientPortalAppointmentCreate,
)

router = APIRouter(prefix="/api/v1/client-portal/assistant", tags=["client-portal"])

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class MyAppointmentsQuery(BaseModel):
    include_past: bool = Field(default=False, description="Also include past and canceled visits")
    limit: int = Field(default=20, ge=1, le=MAX_LIST_ITEMS)


class SessionAvailabilityQuery(BaseModel):
    location_id: str
    service_id: str
    date: date
    earliest_time: time | None = Field(
        default=None,
        description="Only return start times at or after this local studio time, e.g. 17:00",
    )


class BookSessionArgs(BaseModel):
    location_id: str = Field(description="Location ID from list_studio_services, not its name")
    service_id: str
    resource_id: str = Field(description="One of the resource_ids from check_availability")
    starts_at: datetime = Field(
        description="Copy a slot's starts_at from check_availability exactly, offset included"
    )
    notes: str = Field(default="", max_length=1000)
    confirmation_id: SkipJsonSchema[str | None] = None


class PurchaseRef(BaseModel):
    item_type: InvoiceItemType = Field(description="membership or package")
    item_id: str = Field(description="Plan or package id from list_memberships_for_sale")


class AppointmentRef(BaseModel):
    appointment_id: str = Field(description="Appointment id from list_my_appointments")


def _zone(db: TenantSession, location_id: str | None) -> ZoneInfo:
    location = db.get(Location, location_id) if location_id else None
    return ZoneInfo(location.timezone if location is not None else "UTC")


def _local(db: TenantSession, value: datetime, location_id: str | None) -> str:
    return _aware(value).astimezone(_zone(db, location_id)).strftime("%A %B %d, %I:%M %p %Z")


def _names(db: TenantSession, model: Any, ids: set[str | None]) -> dict[str, str]:
    wanted = {item for item in ids if item}
    if not wanted:
        return {}
    return {
        row.id: row.name for row in db.execute(select(model).where(model.id.in_(wanted))).scalars()
    }


def _my_account(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    profile = client_portal.get_profile(principal=principal, database=db)
    commerce = client_portal.get_commerce(principal=principal, database=db)
    modalities = _names(db, Modality, {balance.modality_id for balance in commerce.balances})
    plans = {plan.id: plan.name for plan in commerce.membership_plans}
    offers = {offer.id: offer.name for offer in commerce.package_offers}
    return {
        "first_name": profile.first_name,
        "last_name": profile.last_name,
        "email": profile.email,
        "phone": profile.phone,
        "total_credits": sum(balance.balance for balance in commerce.balances),
        "credits": [
            {
                "modality": modalities.get(balance.modality_id or "", "Any service"),
                "balance": balance.balance,
            }
            for balance in commerce.balances
        ],
        "memberships": [
            {
                "plan": plans.get(membership.plan_id, "Membership"),
                "status": membership.status.value,
                "renews_on": membership.renews_on.isoformat() if membership.renews_on else None,
            }
            for membership in commerce.memberships
        ],
        "packages": [
            {
                "package": offers.get(package.package_offer_id, "Package"),
                "credits_granted": package.credits_granted,
                "expires_on": _aware(package.expires_at).date().isoformat(),
            }
            for package in commerce.packages
        ],
    }


def _my_appointments(db: TenantSession, principal: Principal, args: MyAppointmentsQuery) -> object:
    appointments = client_portal.get_appointments(principal=principal, database=db)
    now = datetime.now(timezone.utc)
    if not args.include_past:
        appointments = [
            item
            for item in appointments
            if _aware(item.starts_at) >= now
            and item.status not in {AppointmentStatus.CANCELED, AppointmentStatus.LATE_CANCELED}
        ]
        appointments.reverse()
    appointments = appointments[: args.limit]
    services = _names(db, Service, {item.service_id for item in appointments})
    locations = _names(db, Location, {item.location_id for item in appointments})
    return [
        {
            "appointment_id": item.id,
            "service": services.get(item.service_id, "Session"),
            "location": locations.get(item.location_id, ""),
            "starts_at": _local(db, item.starts_at, item.location_id),
            "status": item.status.value,
            "can_cancel_online": item.status
            in {AppointmentStatus.CONFIRMED, AppointmentStatus.HELD}
            and _aware(item.starts_at) >= now,
        }
        for item in appointments
    ]


def _my_invoices(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    invoices = client_portal.get_invoices(principal=principal, database=db)
    return [
        {
            "number": invoice.number,
            "date": invoice.created_at.date().isoformat(),
            "status": invoice.status.value,
            "items": [line.description for line in invoice.lines],
            "total": f"${invoice.total_cents / 100:,.2f}",
            "paid": f"${invoice.amount_paid_cents / 100:,.2f}",
            "refunded": f"${invoice.amount_refunded_cents / 100:,.2f}",
        }
        for invoice in invoices[:MAX_LIST_ITEMS]
    ]


def _my_forms(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    forms = client_portal.get_forms(principal=principal, database=db)
    now = datetime.now(timezone.utc)
    results: list[object] = []
    for template in forms.templates:
        latest = next((item for item in forms.submissions if item.template_id == template.id), None)
        expired = bool(latest and latest.expires_at and _aware(latest.expires_at) < now)
        results.append(
            {
                "form": template.name,
                "kind": template.kind.value,
                "required_before_booking": template.required_before_booking,
                "status": "expired"
                if expired
                else latest.status.value
                if latest
                else "not_submitted",
            }
        )
    return results


def _studio_services(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    locations = list(
        db.execute(
            select(Location).where(Location.active.is_(True)).order_by(Location.name)
        ).scalars()
    )
    location_ids = [location.id for location in locations]
    hours = list(
        db.execute(
            select(LocationHours)
            .where(LocationHours.location_id.in_(location_ids))
            .order_by(LocationHours.day_of_week)
        ).scalars()
    )
    services = list(
        db.execute(
            select(Service)
            .where(Service.active.is_(True), Service.location_id.in_(location_ids))
            .order_by(Service.name)
        ).scalars()
    )
    return [
        {
            "location_id": location.id,
            "location": location.name,
            "timezone": location.timezone,
            "hours": [
                f"{DAYS[item.day_of_week]}: "
                + (
                    "closed"
                    if item.closed
                    else f"{item.opens_at:%I:%M %p}-{item.closes_at:%I:%M %p}"
                )
                for item in hours
                if item.location_id == location.id and 0 <= item.day_of_week < 7
            ],
            "services": [
                {
                    "service_id": service.id,
                    "name": service.name,
                    "description": service.description,
                    "duration_minutes": service.duration_minutes,
                    "price": f"${service.price_cents / 100:,.2f}",
                }
                for service in services
                if service.location_id == location.id
            ],
        }
        for location in locations
    ]


def _memberships_for_sale(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    catalog = client_portal.get_catalog(principal=principal, database=db)
    return {
        "membership_plans": [
            {
                "item_id": plan.id,
                "name": plan.name,
                "description": plan.description,
                "price": f"${plan.price_cents / 100:,.2f}",
                "billing_interval": plan.billing_interval,
                "included_credits": plan.included_credits,
            }
            for plan in catalog.membership_plans
        ],
        "package_offers": [
            {
                "item_id": offer.id,
                "name": offer.name,
                "description": offer.description,
                "price": f"${offer.price_cents / 100:,.2f}",
                "included_credits": offer.included_credits,
                "valid_for_days": offer.valid_for_days,
            }
            for offer in catalog.package_offers
        ],
        "buy_online": catalog.card_payments == "demo",
    }


def _bookable_service(db: TenantSession, location_id: str, service_id: str) -> Service:
    location = db.get(Location, location_id)
    service = db.get(Service, service_id)
    if (
        location is None
        or service is None
        or not location.active
        or not service.active
        or service.location_id != location.id
    ):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "That service is not offered at that location; use list_studio_services",
        )
    return service


def _availability(
    db: TenantSession, principal: Principal, args: SessionAvailabilityQuery
) -> object:
    _bookable_service(db, args.location_id, args.service_id)
    availability = list_public_availability(
        db, location_id=args.location_id, service_id=args.service_id, booking_date=args.date
    )
    zone = ZoneInfo(availability.timezone)
    slots = [(slot, _aware(slot.starts_at).astimezone(zone)) for slot in availability.slots]
    if args.earliest_time is not None:
        earliest = args.earliest_time.replace(tzinfo=None)
        slots = [(slot, local) for slot, local in slots if local.time() >= earliest]
    shown = slots[:MAX_LIST_ITEMS]
    result: dict[str, object] = {
        "timezone": availability.timezone,
        "slots": [
            {
                "starts_at": local.isoformat(),
                "local_time": local.strftime("%I:%M %p"),
                "resource_ids": slot.resource_ids,
            }
            for slot, local in shown
        ],
    }
    if len(slots) > len(shown):
        result["more_slots_after"] = shown[-1][1].strftime("%H:%M")
        result["note"] = (
            "More start times exist later in the day; call again with earliest_time "
            "set after the last slot shown."
        )
    return result


def _book(db: TenantSession, principal: Principal, args: BookSessionArgs) -> object:
    _bookable_service(db, args.location_id, args.service_id)
    appointment = client_portal.create_portal_appointment(
        request=ClientPortalAppointmentCreate(
            location_id=args.location_id,
            service_id=args.service_id,
            resource_id=args.resource_id,
            starts_at=args.starts_at,
            notes=args.notes,
            idempotency_key=f"assistant:{args.confirmation_id or principal.client_id}"
            f":{args.starts_at.isoformat()}",
        ),
        principal=principal,
        database=db,
    )
    return {"appointment_id": appointment.id, "status": appointment.status.value}


def _purchasable(db: TenantSession, principal: Principal, args: PurchaseRef) -> tuple[str, int]:
    catalog = client_portal.get_catalog(principal=principal, database=db)
    if catalog.card_payments != "demo":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Online purchases are not available; the front desk can help",
        )
    if args.item_type is InvoiceItemType.PRODUCT:
        raise HTTPException(422, "Products are sold at the front desk")
    items = (
        catalog.membership_plans
        if args.item_type is InvoiceItemType.MEMBERSHIP
        else catalog.package_offers
    )
    item = next((entry for entry in items if entry.id == args.item_id), None)
    if item is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "That item is not for sale; use an item_id from list_memberships_for_sale",
        )
    return item.name, item.price_cents


def _start_purchase(db: TenantSession, principal: Principal, args: PurchaseRef) -> object:
    name, price_cents = _purchasable(db, principal, args)
    return {"checkout": "opened", "item": name, "price": f"${price_cents / 100:,.2f}"}


def _purchase_summary(db: TenantSession, principal: Principal, args: PurchaseRef) -> str:
    name, price_cents = _purchasable(db, principal, args)
    return f"Check out {name} for ${price_cents / 100:,.2f}"


def _own_appointment(db: TenantSession, principal: Principal, appointment_id: str) -> Appointment:
    appointment = db.execute(
        select(Appointment).where(
            Appointment.id == appointment_id, Appointment.client_id == principal.client_id
        )
    ).scalar_one_or_none()
    if appointment is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Appointment not found; use an appointment_id from list_my_appointments",
        )
    return appointment


def _cancel(db: TenantSession, principal: Principal, args: AppointmentRef) -> object:
    appointment = client_portal.cancel_portal_appointment(
        appointment_id=args.appointment_id, principal=principal, database=db
    )
    return {"appointment_id": appointment.id, "status": appointment.status.value}


def _booking_summary(db: TenantSession, _: Principal, args: BookSessionArgs) -> str:
    service = db.get(Service, args.service_id)
    location = db.get(Location, args.location_id)
    name = service.name if service else "a session"
    place = f" at {location.name}" if location else ""
    return f"Book {name}{place} on {_local(db, args.starts_at, args.location_id)}"


def _cancel_summary(db: TenantSession, principal: Principal, args: AppointmentRef) -> str:
    appointment = _own_appointment(db, principal, args.appointment_id)
    service = db.get(Service, appointment.service_id)
    name = service.name if service else "session"
    return f"Cancel your {name} on {_local(db, appointment.starts_at, appointment.location_id)}"


CLIENT_TOOLS: dict[str, AssistantTool] = {
    tool.name: tool
    for tool in (
        AssistantTool(
            "get_my_account",
            "The client's own profile, credit balances, memberships, and packages.",
            NoArguments,
            _my_account,
            Permission.CLIENT_PORTAL,
        ),
        AssistantTool(
            "list_my_appointments",
            "The client's own upcoming visits (or past ones too) with appointment IDs.",
            MyAppointmentsQuery,
            _my_appointments,
            Permission.CLIENT_PORTAL,
        ),
        AssistantTool(
            "list_my_invoices",
            "The client's own invoices and payments.",
            NoArguments,
            _my_invoices,
            Permission.CLIENT_PORTAL,
        ),
        AssistantTool(
            "list_my_forms",
            "The client's waiver and readiness forms and whether each is complete.",
            NoArguments,
            _my_forms,
            Permission.CLIENT_PORTAL,
        ),
        AssistantTool(
            "list_studio_services",
            "Studio locations, opening hours, and bookable services with IDs and prices.",
            NoArguments,
            _studio_services,
            Permission.CLIENT_PORTAL,
        ),
        AssistantTool(
            "list_memberships_for_sale",
            "Membership plans and session packages the studio sells.",
            NoArguments,
            _memberships_for_sale,
            Permission.CLIENT_PORTAL,
        ),
        AssistantTool(
            "check_availability",
            "Open start times for a service at a location on a date.",
            SessionAvailabilityQuery,
            _availability,
            Permission.CLIENT_PORTAL,
        ),
        AssistantTool(
            "book_session",
            "Book a session for the client. Use check_availability first and copy a slot's "
            "starts_at and one of its resource_ids exactly.",
            BookSessionArgs,
            _book,
            Permission.CLIENT_PORTAL,
            lambda args: f"Book session at {args.starts_at.isoformat()}",
            _always,
            _booking_summary,
        ),
        AssistantTool(
            "start_purchase",
            "Open secure checkout for a membership plan or package the client wants to buy. "
            "Card details are entered in checkout, never in chat.",
            PurchaseRef,
            _start_purchase,
            Permission.CLIENT_PORTAL,
            lambda _: "Open checkout",
            _always,
            _purchase_summary,
        ),
        AssistantTool(
            "cancel_my_appointment",
            "Cancel one of the client's upcoming visits.",
            AppointmentRef,
            _cancel,
            Permission.CLIENT_PORTAL,
            lambda _: "Cancel appointment",
            _always,
            _cancel_summary,
        ),
    )
}

CLIENT_REFERENCES: RecordReferences = {"service_id": (Service, "list_studio_services")}


def _system_prompt(db: TenantSession, principal: Principal) -> str:
    organization = db.get(Organization, principal.organization_id)
    client = db.get(Client, principal.client_id)
    assert organization is not None and client is not None
    local_now = datetime.now(ZoneInfo(organization.timezone))
    return (
        "You are Ask Auvora, the personal assistant in the patient portal of "
        f"{organization.name}, a chiropractic and physical therapy clinic. You are helping "
        f"{client.first_name}, a patient. Help only with their own account: their visits, "
        "booking and canceling appointments, visit credits, care plans, packages, invoices, "
        "intake forms, and the clinic's visit types, prices, and hours. You cannot see or discuss "
        "other patients, staff, or the clinic's business; if asked, say you can only help with "
        "their own account and suggest contacting the clinic. The clinic timezone is "
        f"{organization.timezone}; it is now {local_now.isoformat(timespec='minutes')}. "
        "Use the tools for live data, never invent details, and never guess IDs. To book, "
        "find the visit type with list_studio_services, check_availability, then call "
        "book_session with a slot's exact starts_at and resource_id. Bookings and "
        "cancellations are not applied until the patient clicks the Confirm button that the "
        "tool call creates, so never ask for permission in chat first: as soon as the patient "
        "asks to book or cancel and the slot or visit is clear, call book_session or "
        "cancel_my_appointment once, then tell them what will happen and to click Confirm. "
        "If a booking needs a form, tell them to complete it on the Forms tab. "
        "To buy a care plan or visit package, find it with list_memberships_for_sale and call "
        "start_purchase; after they click Confirm, checkout opens for their card. Never ask "
        "for or accept card numbers in chat. You cannot add credits, give refunds, or pay "
        "invoices; point them to the Pay button on the Billing tab or the front desk. "
        "Show times in the clinic timezone and money in dollars. Do not give medical "
        "advice or diagnose symptoms; refer clinical questions to their doctor at the clinic. "
        "Be warm and concise."
    )


@router.post("/chat", response_model=AssistantChatResponse)
def chat(
    request: AssistantChatRequest,
    principal: Annotated[Principal, Depends(client_portal._client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
    client: Annotated[OpenAIChatClient, Depends(get_assistant_client)],
) -> AssistantChatResponse:
    if not client.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Ask Auvora is not configured")
    return converse(
        database,
        principal,
        client,
        _system_prompt(database, principal),
        request,
        list(CLIENT_TOOLS.values()),
        CLIENT_TOOLS,
        CLIENT_REFERENCES,
    )


@router.post("/confirm", response_model=AssistantAction)
def confirm_action(
    request: AssistantConfirmRequest,
    principal: Annotated[Principal, Depends(client_portal._client_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> AssistantAction:
    return confirm(database, principal, request, CLIENT_TOOLS, CLIENT_REFERENCES)
