"""Ask Auvora: the role-aware AI assistant for studio staff.

The assistant calls the same tenant-scoped endpoint functions the UI uses, so
role checks, location access, RLS, validation, and audit logging all apply.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Annotated, Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, ValidationError
from pydantic.json_schema import SkipJsonSchema
from sqlalchemy import select

from . import (
    api,
    assistant_memory,
    communications_api,
    leads,
    quickbooks,
    reports,
    staff_pay,
    studio_settings,
    team,
)
from .audit import record_audit_event
from .authorization import Permission
from .briefing import build_briefing
from .business_analytics import (
    DATASETS,
    AnalyticsFilter,
    BusinessQuery,
    _matches,
    describe_datasets,
    load_rows,
    run_business_query,
)
from .change_analysis import ChangeQuery, explain_change
from .config import Settings, get_settings
from .database import TenantSession
from .dependencies import Principal, get_db, require_permission
from .leads import LeadCreate, LeadFollowUp, LeadResponse, LeadStage
from .models import (
    Appointment,
    AppointmentStatus,
    Client,
    ClientStatus,
    CommunicationChannel,
    InvoiceItemType,
    Lead,
    Location,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    Payment,
    ResourceOperationTask,
    ResourceTaskStatus,
    Service,
    TenantBase,
)
from .schemas import (
    AppointmentCreate,
    AppointmentResponse,
    AppointmentStatusUpdate,
    AssistantAction,
    AssistantCapabilities,
    AssistantChatRequest,
    AssistantChatResponse,
    AssistantConfirmRequest,
    ClientCreate,
    ClientResponse,
    ClientUpdate,
    CommunicationMessageResponse,
    CreditAdjustmentCreate,
    LocationResponse,
    ManualCommunicationCreate,
    MembershipPlanResponse,
    MembershipPlanUpdate,
    PackageOfferResponse,
    PackageOfferUpdate,
    RefundCreate,
    ResourceResponse,
    ResourceTaskCreate,
    ResourceTaskResponse,
    ResourceTaskUpdate,
    ServiceResponse,
    ServiceUpdate,
)
from .studio_settings import OrganizationSettingsUpdate
from .team import StaffInvitationCreate, StaffInvitationResponse, TeamMemberUpdate

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])

MAX_TOOL_ROUNDS = 12
MAX_LIST_ITEMS = 50
MAX_TOOL_RESULT_CHARS = 12_000


class AssistantConfigurationError(Exception):
    pass


class AssistantProviderError(Exception):
    pass


class ToolFunction(BaseModel):
    name: str
    arguments: str = "{}"


class ToolCall(BaseModel):
    id: str
    type: str = "function"
    function: ToolFunction


class ChatMessage(BaseModel):
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)


class _Choice(BaseModel):
    message: ChatMessage


class _Completion(BaseModel):
    choices: list[_Choice]


class OpenAIChatClient:
    def __init__(self, settings: Settings) -> None:
        self._api_key = settings.openai_api_key
        self._model = settings.openai_model
        self._api_base = settings.openai_api_base.rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ChatMessage:
        if not self._api_key:
            raise AssistantConfigurationError("Ask Auvora is not configured")
        try:
            response = httpx.post(
                f"{self._api_base}/v1/chat/completions",
                json={"model": self._model, "messages": messages, "tools": tools},
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=60,
            )
        except httpx.HTTPError as exc:
            raise AssistantProviderError("The AI provider could not be reached") from exc
        if not response.is_success:
            raise AssistantProviderError("The AI provider rejected the request")
        try:
            completion = _Completion.model_validate_json(response.text)
        except ValidationError as exc:
            raise AssistantProviderError("The AI provider returned an invalid response") from exc
        if not completion.choices:
            raise AssistantProviderError("The AI provider returned no answer")
        return completion.choices[0].message


def get_assistant_client() -> OpenAIChatClient:
    return OpenAIChatClient(get_settings())


class NoArguments(BaseModel):
    pass


class LocationFilter(BaseModel):
    location_id: str | None = None


class AppointmentQuery(BaseModel):
    starts_after: datetime | None = Field(
        default=None, description="ISO 8601 with UTC offset; defaults to now"
    )
    starts_before: datetime | None = Field(default=None, description="ISO 8601 with UTC offset")
    location_id: str | None = None
    limit: int = Field(default=25, ge=1, le=MAX_LIST_ITEMS)


class ClientQuery(BaseModel):
    query: str | None = Field(default=None, description="Name, email, or phone fragment")
    status: ClientStatus | None = None


class InsightsQuery(BaseModel):
    start_date: date | None = None
    end_date: date | None = None
    location_id: str | None = None


class ResourceTaskQuery(BaseModel):
    location_id: str | None = None
    status: ResourceTaskStatus | None = None


class AvailabilityQuery(BaseModel):
    location_id: str
    service_id: str
    date: date


class AppointmentStatusChange(BaseModel):
    appointment_id: str
    status: AppointmentStatus


def _dump(value: object, model: type[BaseModel] | None = None) -> object:
    if isinstance(value, list):
        return [_dump(item, model) for item in value[:MAX_LIST_ITEMS]]
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if model is not None:
        return model.model_validate(value).model_dump(mode="json")
    return value


def _dashboard(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    return _dump(api.dashboard(principal=principal, database=db))


def _locations(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    return _dump(api.list_locations(principal=principal, database=db), LocationResponse)


def _services(db: TenantSession, principal: Principal, args: LocationFilter) -> object:
    services = api.list_services(principal=principal, database=db, location_id=args.location_id)
    return _dump(services, ServiceResponse)


def _resources(db: TenantSession, principal: Principal, args: LocationFilter) -> object:
    resources = api.list_resources(principal=principal, database=db, location_id=args.location_id)
    return _dump(resources, ResourceResponse)


def _resource_tasks(db: TenantSession, principal: Principal, args: ResourceTaskQuery) -> object:
    tasks = api.list_resource_tasks(
        principal=principal,
        database=db,
        location_id=args.location_id,
        resource_id=None,
        task_status=args.status,
        task_type=None,
    )
    return _dump(tasks, ResourceTaskResponse)


def _appointments(db: TenantSession, principal: Principal, args: AppointmentQuery) -> object:
    appointments = api.list_appointments(
        principal=principal,
        database=db,
        location_id=args.location_id,
        starts_after=args.starts_after or datetime.now(timezone.utc),
    )
    if args.starts_before is not None:
        appointments = [
            appointment
            for appointment in appointments
            if _aware(appointment.starts_at) < _aware(args.starts_before)
        ]
    appointments = appointments[: args.limit]
    client_names = {
        client.id: f"{client.first_name} {client.last_name}"
        for client in db.execute(
            select(Client).where(Client.id.in_({item.client_id for item in appointments}))
        ).scalars()
    }
    service_names = {
        service.id: service.name
        for service in db.execute(
            select(Service).where(Service.id.in_({item.service_id for item in appointments}))
        ).scalars()
    }
    organization = db.get(Organization, principal.organization_id)
    studio_zone = ZoneInfo(organization.timezone if organization else "UTC")
    results: list[object] = []
    for appointment in appointments:
        row = AppointmentResponse.model_validate(appointment).model_dump(mode="json")
        row["starts_at_studio_time"] = (
            _aware(appointment.starts_at).astimezone(studio_zone).strftime("%A %B %d, %I:%M %p")
        )
        row["client_name"] = client_names.get(appointment.client_id, "")
        row["service_name"] = service_names.get(appointment.service_id, "")
        results.append(row)
    return results


def _clients(db: TenantSession, principal: Principal, args: ClientQuery) -> object:
    clients = api.list_clients(
        _principal=principal, database=db, query=args.query, client_status=args.status
    )
    terms = (args.query or "").lower().split()
    if not clients and len(terms) > 1:
        candidates = api.list_clients(
            _principal=principal, database=db, query=terms[0], client_status=args.status
        )
        clients = [
            client
            for client in candidates
            if all(
                term in f"{client.first_name} {client.last_name} {client.email}".lower()
                for term in terms
            )
        ]
    return _dump(clients, ClientResponse)


def _insights(db: TenantSession, principal: Principal, args: InsightsQuery) -> object:
    report = reports.insights_report(
        principal=principal,
        database=db,
        start_date=args.start_date,
        end_date=args.end_date,
        location_id=args.location_id,
    )
    return _percentages(_dump(report))


def _percentages(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: f"{item}%" if key.endswith("_rate") else _percentages(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_percentages(item) for item in value]
    return value


def _availability(db: TenantSession, principal: Principal, args: AvailabilityQuery) -> object:
    return _dump(
        api.availability(
            principal=principal,
            database=db,
            location_id=args.location_id,
            service_id=args.service_id,
            booking_date=args.date,
        )
    )


def _create_client(db: TenantSession, principal: Principal, args: ClientCreate) -> object:
    return _dump(api.create_client(request=args, principal=principal, database=db), ClientResponse)


def _book(db: TenantSession, principal: Principal, args: AppointmentCreate) -> object:
    appointment = api.book_appointment(request=args, principal=principal, database=db)
    return _dump(appointment, AppointmentResponse)


def _change_status(
    db: TenantSession, principal: Principal, args: AppointmentStatusChange
) -> object:
    appointment = api.update_appointment_status(
        appointment_id=args.appointment_id,
        request=AppointmentStatusUpdate(status=args.status),
        principal=principal,
        database=db,
    )
    return _dump(appointment, AppointmentResponse)


def _create_task(db: TenantSession, principal: Principal, args: ResourceTaskCreate) -> object:
    task = api.create_resource_operation_task(request=args, principal=principal, database=db)
    return _dump(task, ResourceTaskResponse)


def _queue_message(
    db: TenantSession, principal: Principal, args: ManualCommunicationCreate
) -> object:
    message = communications_api.create_manual_communication(
        request=args, principal=principal, database=db
    )
    return _dump(message, CommunicationMessageResponse)


class ClientRef(BaseModel):
    client_id: str


class ClientUpdateArgs(ClientUpdate):
    client_id: str


class ResourceTaskUpdateArgs(ResourceTaskUpdate):
    task_id: str


class LeadQuery(BaseModel):
    query: str | None = Field(default=None, description="Name, email, phone, or interest")
    stage: LeadStage | None = None


class LeadFollowUpArgs(LeadFollowUp):
    lead_id: str


class LeadRef(BaseModel):
    lead_id: str


class RefundArgs(BaseModel):
    payment_id: str = Field(description="Payment ID from get_client_account invoices")
    amount_cents: int = Field(gt=0, le=100_000_000)
    reason: str = Field(min_length=1, max_length=4000)
    confirmation_id: SkipJsonSchema[str | None] = None


class CreditAdjustmentArgs(BaseModel):
    client_id: str
    amount: int = Field(ge=-10000, le=10000, description="Credits to add (negative removes)")
    modality_id: str | None = None
    reason: str = Field(min_length=1, max_length=4000)
    confirmation_id: SkipJsonSchema[str | None] = None


class TeamMemberUpdateArgs(TeamMemberUpdate):
    membership_id: str = Field(description="Membership ID from get_team")


class ServiceUpdateArgs(ServiceUpdate):
    service_id: str


class OfferActiveArgs(BaseModel):
    item_type: InvoiceItemType
    item_id: str = Field(description="Membership plan or package offer ID")
    active: bool


def _client_account(db: TenantSession, principal: Principal, args: ClientRef) -> object:
    commerce = api.get_client_commerce(
        client_id=args.client_id, _principal=principal, database=db
    ).model_dump(mode="json")
    commerce["credit_entries"] = commerce["credit_entries"][-20:]
    invoices = api.list_client_invoices(client_id=args.client_id, principal=principal, database=db)
    commerce["invoices"] = [
        invoice.model_dump(mode="json", exclude={"events"}) for invoice in invoices[:20]
    ]
    return commerce


def _client_forms(db: TenantSession, principal: Principal, args: ClientRef) -> object:
    safety = api.get_client_safety(client_id=args.client_id, principal=principal, database=db)
    return safety.model_dump(mode="json")


def _update_client(db: TenantSession, principal: Principal, args: ClientUpdateArgs) -> object:
    request = ClientUpdate.model_validate(
        args.model_dump(exclude={"client_id"}, exclude_unset=True)
    )
    client = api.update_client(
        client_id=args.client_id, request=request, principal=principal, database=db
    )
    return _dump(client, ClientResponse)


def _update_task(db: TenantSession, principal: Principal, args: ResourceTaskUpdateArgs) -> object:
    request = ResourceTaskUpdate.model_validate(
        args.model_dump(exclude={"task_id"}, exclude_unset=True)
    )
    task = api.update_resource_operation_task(
        task_id=args.task_id, request=request, principal=principal, database=db
    )
    return _dump(task, ResourceTaskResponse)


def _leads(db: TenantSession, principal: Principal, args: LeadQuery) -> object:
    found = leads.list_leads(_principal=principal, database=db, query=args.query, stage=args.stage)
    return _dump(found, LeadResponse)


def _create_lead(db: TenantSession, principal: Principal, args: LeadCreate) -> object:
    return _dump(leads.create_lead(request=args, principal=principal, database=db), LeadResponse)


def _follow_up(db: TenantSession, principal: Principal, args: LeadFollowUpArgs) -> object:
    request = LeadFollowUp.model_validate(args.model_dump(exclude={"lead_id"}, exclude_unset=True))
    lead = leads.record_follow_up(
        lead_id=args.lead_id, request=request, principal=principal, database=db
    )
    return _dump(lead, LeadResponse)


def _convert_lead(db: TenantSession, principal: Principal, args: LeadRef) -> object:
    return _dump(leads.convert_lead(lead_id=args.lead_id, principal=principal, database=db))


def _sales_catalog(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    return _dump(api.get_commerce_catalog(principal=principal, database=db))


def _team(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    return _dump(team.get_team(_principal=principal, database=db))


def _studio_settings(db: TenantSession, principal: Principal, _: NoArguments) -> object:
    return _dump(studio_settings.get_settings_overview(principal=principal, database=db))


def _message_threads(db: TenantSession, principal: Principal, args: LocationFilter) -> object:
    threads = communications_api.list_communication_threads(
        principal=principal, database=db, location_id=args.location_id, query=""
    )
    return _dump(threads)


def _refund(db: TenantSession, principal: Principal, args: RefundArgs) -> object:
    invoice = api.create_payment_refund(
        payment_id=args.payment_id,
        request=RefundCreate(
            amount_cents=args.amount_cents,
            reason=args.reason,
            idempotency_key=f"assistant:{args.confirmation_id or uuid.uuid4().hex}",
        ),
        principal=principal,
        database=db,
    )
    return invoice.model_dump(mode="json", exclude={"events"})


def _adjust_credits(db: TenantSession, principal: Principal, args: CreditAdjustmentArgs) -> object:
    commerce = api.create_credit_adjustment(
        client_id=args.client_id,
        request=CreditAdjustmentCreate(
            amount=args.amount,
            modality_id=args.modality_id,
            reason=args.reason,
            reference_key=f"assistant:{args.confirmation_id or uuid.uuid4().hex}",
        ),
        principal=principal,
        database=db,
    )
    return {"balances": commerce.model_dump(mode="json")["balances"]}


def _invite_staff(db: TenantSession, principal: Principal, args: StaffInvitationCreate) -> object:
    invitation = team.invite_staff(
        request=args,
        principal=principal,
        database=db,
        clerk=team.ClerkInvitations(get_settings()),
    )
    return _dump(invitation, StaffInvitationResponse)


def _update_member(db: TenantSession, principal: Principal, args: TeamMemberUpdateArgs) -> object:
    request = TeamMemberUpdate.model_validate(
        args.model_dump(exclude={"membership_id"}, exclude_unset=True)
    )
    return _dump(
        team.update_member(
            membership_id=args.membership_id, request=request, principal=principal, database=db
        )
    )


def _update_service(db: TenantSession, principal: Principal, args: ServiceUpdateArgs) -> object:
    request = ServiceUpdate.model_validate(
        args.model_dump(exclude={"service_id"}, exclude_unset=True)
    )
    service = api.update_service(
        service_id=args.service_id, request=request, principal=principal, database=db
    )
    return _dump(service, ServiceResponse)


def _set_offer_active(db: TenantSession, principal: Principal, args: OfferActiveArgs) -> object:
    if args.item_type is InvoiceItemType.PRODUCT:
        raise HTTPException(422, "Products are retired or restored on the Sales page")
    if args.item_type is InvoiceItemType.MEMBERSHIP:
        plan = api.update_membership_plan(
            plan_id=args.item_id,
            request=MembershipPlanUpdate(active=args.active),
            principal=principal,
            database=db,
        )
        return _dump(plan, MembershipPlanResponse)
    offer = api.update_package_offer(
        offer_id=args.item_id,
        request=PackageOfferUpdate(active=args.active),
        principal=principal,
        database=db,
    )
    return _dump(offer, PackageOfferResponse)


def _update_studio(
    db: TenantSession, principal: Principal, args: OrganizationSettingsUpdate
) -> object:
    return _dump(
        studio_settings.update_organization(request=args, principal=principal, database=db)
    )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _always(_: Any) -> bool:
    return True


CONFIRM_STATUSES = frozenset(
    {AppointmentStatus.CANCELED, AppointmentStatus.LATE_CANCELED, AppointmentStatus.NO_SHOW}
)


@dataclass(frozen=True)
class AssistantTool:
    name: str
    description: str
    arguments: type[BaseModel]
    handler: Callable[[TenantSession, Principal, Any], object]
    permission: Permission
    summary: Callable[[Any], str] | None = None
    needs_confirmation: Callable[[Any], bool] | None = None
    detailed_summary: Callable[[TenantSession, Principal, Any], str] | None = None

    @property
    def writes(self) -> bool:
        return self.summary is not None

    def describe(self, db: TenantSession, principal: Principal, arguments: Any) -> str:
        if self.detailed_summary is not None:
            return self.detailed_summary(db, principal, arguments)
        assert self.summary is not None
        return self.summary(arguments)

    def definition(self) -> dict[str, Any]:
        description = self.description
        if self.needs_confirmation is _always:
            description += " The user must click Confirm before it takes effect."
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": description,
                "parameters": self.arguments.model_json_schema(),
            },
        }


def _contact(args: Any) -> str:
    details = [
        f"{label} {value}"
        for label, value in (("email", args.email), ("phone", args.phone))
        if value
    ]
    return f" ({', '.join(details)})" if details else ""


class ClientGroupMessage(BaseModel):
    filters: list[AnalyticsFilter] = Field(
        default_factory=list,
        max_length=10,
        description="Filters on the clients dataset (same fields and ops as query_business_data)",
    )
    channel: CommunicationChannel
    subject: str = Field(default="", max_length=200)
    body: str = Field(
        min_length=1,
        max_length=2000,
        description="Message text; {first_name} is replaced with each client's first name",
    )
    marketing: bool = Field(
        default=False,
        description="True for promotions, offers and win-backs (needs marketing consent)",
    )
    max_recipients: int = Field(default=50, ge=1, le=200)


def _group_recipients(
    db: TenantSession, principal: Principal, args: ClientGroupMessage
) -> list[dict[str, Any]]:
    fields = set(DATASETS["clients"].fields)
    unknown = [item.field for item in args.filters if item.field not in fields]
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Unknown client field(s) {unknown}; available: {sorted(fields)}",
        )
    rows = load_rows(db, principal, "clients")[0]
    matched = [row for row in rows if all(_matches(row, item) for item in args.filters)]
    if not matched:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "No clients match these filters; days_since_last_visit is empty for clients "
            "who have never completed a visit (use op is_empty to target them)",
        )
    if len(matched) > args.max_recipients:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"{len(matched)} clients match; narrow the filters or raise max_recipients (up to 200)",
        )
    return matched


def _group_summary(db: TenantSession, principal: Principal, args: ClientGroupMessage) -> str:
    recipients = _group_recipients(db, principal, args)
    names = ", ".join(row["client_name"] for row in recipients[:5])
    more = f" and {len(recipients) - 5} more" if len(recipients) > 5 else ""
    return (
        f"Send {args.channel.value} to {len(recipients)} client(s) ({names}{more}): "
        f'"{args.body[:160]}"'
    )


def _message_group(db: TenantSession, principal: Principal, args: ClientGroupMessage) -> object:
    recipients = _group_recipients(db, principal, args)
    default_location = next(iter(principal.location_ids), None) or next(
        iter(db.execute(select(Location.id).where(Location.active.is_(True))).scalars()), None
    )
    results: dict[str, int] = {}
    skipped: list[str] = []
    for row in recipients:
        location_id = row.get("_location_id") or default_location
        if location_id is None or not principal.can_access_location(location_id):
            skipped.append(row["client_name"])
            continue
        try:
            with db.begin_nested():
                message = communications_api.create_manual_communication(
                    request=ManualCommunicationCreate(
                        client_id=row["_client_id"],
                        location_id=location_id,
                        channel=args.channel,
                        subject=args.subject.replace("{first_name}", row["_first_name"]),
                        body=args.body.replace("{first_name}", row["_first_name"]),
                        marketing=args.marketing,
                    ),
                    principal=principal,
                    database=db,
                )
        except HTTPException:
            skipped.append(row["client_name"])
            continue
        state = (
            message.status.value if message.last_error == "" else "not sent: " + message.last_error
        )
        results[state] = results.get(state, 0) + 1
    return {"recipients": len(recipients), "results": results, "skipped": skipped[:20]}


def _money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


class StaffPayQuery(BaseModel):
    start_date: date | None = Field(
        default=None,
        description="First day of the pay period. Omit both dates for this month to date, "
        "which matches the Team page.",
    )
    end_date: date | None = Field(
        default=None, description="Last day, inclusive. Omit for today (studio time)."
    )


def _quickbooks_status(db: TenantSession, _principal: Principal, _args: NoArguments) -> object:
    state = quickbooks.build_status(db, get_settings())
    if not state.configured:
        return {"connected": False, "note": "QuickBooks isn't set up for this CRM yet."}
    if not state.connected:
        return {"connected": False, "note": "An owner can connect QuickBooks in Settings."}
    return {
        "connected": True,
        "company": state.company_name,
        "sending_sales_from": str(state.sync_from),
        "last_sync": state.last_sync_at.isoformat() if state.last_sync_at else "never",
        "last_error": state.last_error or "none",
        "sales_sent": state.synced_sales,
        "refunds_sent": state.synced_refunds,
        "customers_sent": state.synced_customers,
        "syncs_automatically": state.auto_sync,
    }


class StaffPayRateSet(BaseModel):
    user_id: str = Field(description="Team member user_id from get_staff_pay")
    hourly_rate_dollars: float | None = Field(default=None, ge=0, le=1000)
    session_rate_dollars: float | None = Field(default=None, ge=0, le=1000)
    commission_percent: float | None = Field(default=None, ge=0, le=100)


def _staff_pay(db: TenantSession, principal: Principal, args: StaffPayQuery) -> object:
    report = staff_pay.build_report(
        db, args.start_date, args.end_date, staff_pay.visible_locations(principal), principal.role
    )
    return {
        "period": f"{report.start_date} to {report.end_date}",
        "note": report.note,
        "total_estimated_pay": _money(report.total_pay_cents),
        "total_sessions": report.total_sessions,
        "total_session_hours": report.total_hours,
        "staff": [
            {
                "user_id": row.user_id,
                "name": row.name,
                "role": row.role.value,
                "completed_sessions": row.sessions,
                "session_hours": row.hours,
                "sales_rung_up": _money(row.sales_cents),
                "rates": f"{_money(row.hourly_rate_cents)}/hr, "
                f"{_money(row.session_rate_cents)}/session, "
                f"{row.commission_percent:g}% commission",
                "hourly_pay": _money(row.hourly_pay_cents),
                "session_pay": _money(row.session_pay_cents),
                "commission": _money(row.commission_cents),
                "estimated_pay": _money(row.total_pay_cents),
                "you_can_change_rate": row.can_edit_rate,
            }
            for row in report.staff
        ],
    }


def _cents(dollars: float | None) -> int | None:
    return None if dollars is None else round(dollars * 100)


def _rate_changes(args: StaffPayRateSet) -> str:
    parts = []
    if args.hourly_rate_dollars is not None:
        parts.append(f"{_money(round(args.hourly_rate_dollars * 100))}/hr")
    if args.session_rate_dollars is not None:
        parts.append(f"{_money(round(args.session_rate_dollars * 100))}/session")
    if args.commission_percent is not None:
        parts.append(f"{args.commission_percent:g}% commission")
    return ", ".join(parts) or "no changes"


def _set_staff_pay_rate(db: TenantSession, principal: Principal, args: StaffPayRateSet) -> object:
    staff_pay.set_rate(
        db,
        principal,
        args.user_id,
        staff_pay.StaffPayRateUpdate(
            hourly_rate_cents=_cents(args.hourly_rate_dollars),
            session_rate_cents=_cents(args.session_rate_dollars),
            commission_percent=args.commission_percent,
        ),
    )
    return {"saved": True, "rates": _rate_changes(args)}


def _staff_pay_rate_summary(db: TenantSession, _principal: Principal, args: StaffPayRateSet) -> str:
    name = staff_pay.staff_name(db, args.user_id) or "this team member"
    return f"Set {name}'s pay to {_rate_changes(args)}"


TOOLS: dict[str, AssistantTool] = {
    tool.name: tool
    for tool in (
        AssistantTool(
            "get_dashboard",
            "Studio KPIs, the next upcoming sessions, and resources needing attention.",
            NoArguments,
            _dashboard,
            Permission.REPORT_READ,
        ),
        AssistantTool(
            "list_locations",
            "Studio locations with IDs and timezones.",
            NoArguments,
            _locations,
            Permission.LOCATION_READ,
        ),
        AssistantTool(
            "list_services",
            "Bookable services (modality, duration, price) with IDs.",
            LocationFilter,
            _services,
            Permission.CATALOG_READ,
        ),
        AssistantTool(
            "list_resources",
            "Rooms and equipment with status. Any status other than available (maintenance, "
            "out_of_service, turnaround) means the resource needs attention.",
            LocationFilter,
            _resources,
            Permission.RESOURCE_READ,
        ),
        AssistantTool(
            "list_resource_tasks",
            "Turnaround, cleaning, sanitation, and maintenance tasks. Does not include "
            "resource status; use list_resources or get_dashboard for that.",
            ResourceTaskQuery,
            _resource_tasks,
            Permission.RESOURCE_READ,
        ),
        AssistantTool(
            "list_appointments",
            "Appointments starting in a time window, with client and service names.",
            AppointmentQuery,
            _appointments,
            Permission.APPOINTMENT_READ,
        ),
        AssistantTool(
            "search_clients",
            "Find clients by name, email, or phone.",
            ClientQuery,
            _clients,
            Permission.CLIENT_READ,
        ),
        AssistantTool(
            "get_client_account",
            "A client's memberships, packages, credit balances, recent credit history, and "
            "invoices with payment IDs.",
            ClientRef,
            _client_account,
            Permission.COMMERCE_READ,
        ),
        AssistantTool(
            "get_client_forms",
            "A client's waiver and readiness forms, submissions, and safety flags.",
            ClientRef,
            _client_forms,
            Permission.SAFETY_READ,
        ),
        AssistantTool(
            "list_leads",
            "Prospects with stage, interest, and next follow-up date.",
            LeadQuery,
            _leads,
            Permission.CLIENT_READ,
        ),
        AssistantTool(
            "list_sales_catalog",
            "Active membership plans and package offers with prices and IDs.",
            NoArguments,
            _sales_catalog,
            Permission.COMMERCE_READ,
        ),
        AssistantTool(
            "list_message_threads",
            "Client conversation threads in the inbox with last message and status.",
            LocationFilter,
            _message_threads,
            Permission.COMMUNICATION_READ,
        ),
        AssistantTool(
            "get_team",
            "Staff members with roles, locations, membership IDs, and pending invitations.",
            NoArguments,
            _team,
            Permission.STAFF_READ,
        ),
        AssistantTool(
            "get_studio_settings",
            "Studio details, locations, addresses, and opening hours.",
            NoArguments,
            _studio_settings,
            Permission.ORGANIZATION_READ,
        ),
        AssistantTool(
            "get_insights",
            "Revenue, utilization, retention, membership, and downtime report for a date range "
            "(defaults to the last 30 days).",
            InsightsQuery,
            _insights,
            Permission.REPORT_READ,
        ),
        AssistantTool(
            "explain_change",
            "Explain why a number went up or down: compares a period with the previous "
            "equal-length period (or a chosen one) and ranks the biggest drivers by service, "
            "location, source, weekday or any other field. Use for 'why is revenue down', "
            "'why are bookings up', 'what changed with leads'. Metric is count or "
            "sum:<numeric field> (e.g. invoices sum:net_revenue).",
            ChangeQuery,
            lambda db, principal, args: explain_change(db, principal, args),
            Permission.REPORT_READ,
        ),
        AssistantTool(
            "get_staff_pay",
            "Payroll and commission estimate per team member for a pay period: completed "
            "sessions, session hours, sales they rang up, their pay rates, and estimated "
            "hourly, per-session and commission pay. Use for 'what do I owe Sam', payroll, "
            "commissions, or staff pay this period.",
            StaffPayQuery,
            _staff_pay,
            Permission.STAFF_MANAGE,
        ),
        AssistantTool(
            "set_staff_pay_rate",
            "Change a team member's hourly rate, per-session rate or commission percent. "
            "Only include the rates being changed.",
            StaffPayRateSet,
            _set_staff_pay_rate,
            Permission.STAFF_MANAGE,
            _rate_changes,
            needs_confirmation=lambda _args: True,
            detailed_summary=_staff_pay_rate_summary,
        ),
        AssistantTool(
            "get_quickbooks_status",
            "Whether QuickBooks is connected, which company, when sales last synced, any "
            "sync error, and how many sales, refunds and customers have been sent.",
            NoArguments,
            _quickbooks_status,
            Permission.REPORT_READ,
        ),
        AssistantTool(
            "get_goals_and_notes",
            "This month's goals with progress and pace, and the notes this user asked you "
            "to remember (with memory_id).",
            NoArguments,
            assistant_memory.list_memory,
            Permission.APPOINTMENT_READ,
        ),
        AssistantTool(
            "set_goal",
            "Set or change a monthly target: revenue (dollars), completed_visits, "
            "new_members, new_leads or new_clients.",
            assistant_memory.GoalSet,
            assistant_memory.set_goal,
            Permission.REPORT_READ,
            lambda args: (
                f"Set {args.metric.replace('_', ' ')} goal to {args.target:g}"
                + (f" for {args.month}" if args.month else " for this month")
            ),
        ),
        AssistantTool(
            "remember",
            "Remember a preference, fact or standing instruction for future chats, e.g. "
            "'keep answers under 3 sentences' or 'our busiest season is January'.",
            assistant_memory.NoteCreate,
            assistant_memory.remember,
            Permission.APPOINTMENT_READ,
            lambda args: f"Remember: {args.note}",
        ),
        AssistantTool(
            "forget",
            "Forget a remembered note or delete a goal by memory_id.",
            assistant_memory.MemoryDelete,
            assistant_memory.forget,
            Permission.APPOINTMENT_READ,
            lambda args: "Forgot that",
        ),
        AssistantTool(
            "get_daily_briefing",
            "Today's briefing: schedule, yesterday's results, revenue vs last month, leads to "
            "follow up, members at risk, expiring packages, maintenance blockers, forms to "
            "review, unread messages, and the top recommended actions. Use it for 'brief me', "
            "'how are we doing', 'what should I focus on' and similar.",
            NoArguments,
            lambda db, principal, _args: build_briefing(db, principal),
            Permission.APPOINTMENT_READ,
        ),
        AssistantTool(
            "message_client_group",
            "Send the same email or SMS to every client matching filters on the clients "
            "dataset, e.g. members not seen in 21+ days (has_active_membership eq true, "
            "days_since_last_visit gte 21) or past regulars (completed_visits gte 3). Use "
            "{first_name} for personalization. Consent and quiet hours are enforced. Waits "
            "for Confirm; the confirmation lists the recipients.",
            ClientGroupMessage,
            _message_group,
            Permission.COMMUNICATION_SEND,
            lambda args: f"Send {args.channel.value} to a group of clients",
            _always,
            _group_summary,
        ),
        AssistantTool(
            "query_business_data",
            "Answer any analytical business question from live data: count, total, average, "
            "rank and compare records grouped by any field or by date/week/month/quarter/year/"
            "weekday/hour, over any date range and with filters (ops: eq, ne, in, not_in, "
            "contains, gt, gte, lt, lte, is_empty, not_empty). Money fields are dollars. "
            "Call it several times to compute rates, trends or comparisons (e.g. leads by "
            "source vs. converted leads by source). Datasets and fields: " + describe_datasets(),
            BusinessQuery,
            lambda db, principal, args: run_business_query(db, principal, args),
            Permission.REPORT_READ,
        ),
        AssistantTool(
            "check_availability",
            "Open start times and ready resources for a service on a date.",
            AvailabilityQuery,
            _availability,
            Permission.APPOINTMENT_READ,
        ),
        AssistantTool(
            "create_client",
            "Create a client profile.",
            ClientCreate,
            _create_client,
            Permission.CLIENT_MANAGE,
            lambda args: f"Created client {args.first_name} {args.last_name}{_contact(args)}",
        ),
        AssistantTool(
            "update_client",
            "Update a client's name, email, phone, zip code, city, birth date, status, home "
            "location, or notes. "
            "Only send the fields that change.",
            ClientUpdateArgs,
            _update_client,
            Permission.CLIENT_MANAGE,
            lambda args: (
                "Updated client " + ", ".join(sorted(args.model_fields_set - {"client_id"}))
            ),
        ),
        AssistantTool(
            "book_appointment",
            "Book a confirmed appointment. Use check_availability first for a valid start "
            "time and resource. starts_at must be ISO 8601 with UTC offset.",
            AppointmentCreate,
            _book,
            Permission.APPOINTMENT_MANAGE,
            lambda args: f"Booked appointment at {args.starts_at.isoformat()}",
        ),
        AssistantTool(
            "update_appointment_status",
            "Move an appointment through check-in, service, completion, cancellation, or "
            "no-show. Cancellations and no-shows wait for the user to click Confirm.",
            AppointmentStatusChange,
            _change_status,
            Permission.APPOINTMENT_MANAGE,
            lambda args: f"Set appointment status to {args.status.value.replace('_', ' ')}",
            lambda args: args.status in CONFIRM_STATUSES,
        ),
        AssistantTool(
            "create_resource_task",
            "Create a cleaning, sanitation, inspection, maintenance, or repair task for a "
            "resource. Set blocks_booking only when the resource must not be booked.",
            ResourceTaskCreate,
            _create_task,
            Permission.RESOURCE_OPERATE,
            lambda args: f"Created {args.task_type.value} task: {args.title}",
        ),
        AssistantTool(
            "update_resource_task",
            "Start, complete, or edit a resource task. Only send the fields that change.",
            ResourceTaskUpdateArgs,
            _update_task,
            Permission.RESOURCE_OPERATE,
            lambda args: (
                "Updated resource task"
                + (f" to {args.status.value.replace('_', ' ')}" if args.status else "")
            ),
        ),
        AssistantTool(
            "queue_client_message",
            "Queue an email or SMS to a client. Consent and quiet hours are enforced by "
            "the messaging system. When the user dictates the subject or body, copy it "
            "character for character, including punctuation. Never fill in, replace, or "
            "personalize words in dictated text, even words like 'name' or 'full-name'.",
            ManualCommunicationCreate,
            _queue_message,
            Permission.COMMUNICATION_SEND,
            lambda args: f"Queued {args.channel.value} to client",
        ),
        AssistantTool(
            "create_lead",
            "Add a prospect (walk-in, phone, website, referral, social, event, other).",
            LeadCreate,
            _create_lead,
            Permission.CLIENT_MANAGE,
            lambda args: f"Added lead {args.first_name} {args.last_name}".strip() + _contact(args),
        ),
        AssistantTool(
            "record_lead_follow_up",
            "Log a follow-up note on a lead, optionally change its stage and next follow-up "
            "date. Use convert_lead_to_client instead of stage won.",
            LeadFollowUpArgs,
            _follow_up,
            Permission.CLIENT_MANAGE,
            lambda _: "Recorded lead follow-up",
        ),
        AssistantTool(
            "convert_lead_to_client",
            "Turn a lead with an email address into a client profile.",
            LeadRef,
            _convert_lead,
            Permission.CLIENT_MANAGE,
            lambda _: "Converted lead to client",
        ),
        AssistantTool(
            "refund_payment",
            "Refund all or part of a payment. Look up the payment ID and refundable amount "
            "with get_client_account first.",
            RefundArgs,
            _refund,
            Permission.PAYMENT_REFUND,
            lambda args: f"Refund {_money(args.amount_cents)}: {args.reason}",
            _always,
        ),
        AssistantTool(
            "adjust_credits",
            "Add or remove session credits on a client's account with a reason.",
            CreditAdjustmentArgs,
            _adjust_credits,
            Permission.CREDIT_ADJUST,
            lambda args: (
                f"{'Add' if args.amount > 0 else 'Remove'} {abs(args.amount)} "
                f"credit{'s' if abs(args.amount) != 1 else ''}: {args.reason}"
            ),
            _always,
        ),
        AssistantTool(
            "invite_staff",
            "Invite a new staff member by email with a role and location IDs.",
            StaffInvitationCreate,
            _invite_staff,
            Permission.STAFF_MANAGE,
            lambda args: f"Invite {args.email} as {args.role.value.replace('_', ' ')}",
            _always,
        ),
        AssistantTool(
            "update_team_member",
            "Change a staff member's role, locations, or deactivate them. Only send the fields "
            "that change.",
            TeamMemberUpdateArgs,
            _update_member,
            Permission.STAFF_MANAGE,
            lambda args: (
                "Update team member " + ", ".join(sorted(args.model_fields_set - {"membership_id"}))
            ),
            _always,
        ),
        AssistantTool(
            "update_service",
            "Change a service's name, description, duration, buffers, price, or active state. "
            "price_cents is in cents. Only send the fields that change.",
            ServiceUpdateArgs,
            _update_service,
            Permission.CATALOG_MANAGE,
            lambda args: (
                "Update service " + ", ".join(sorted(args.model_fields_set - {"service_id"}))
            ),
            _always,
        ),
        AssistantTool(
            "set_sales_offer_active",
            "Start or stop selling a membership plan or package offer.",
            OfferActiveArgs,
            _set_offer_active,
            Permission.COMMERCE_MANAGE,
            lambda args: f"{'Start' if args.active else 'Stop'} selling {args.item_type.value}",
            _always,
        ),
        AssistantTool(
            "update_studio_details",
            "Change the studio's name, descriptor, or timezone.",
            OrganizationSettingsUpdate,
            _update_studio,
            Permission.ORGANIZATION_MANAGE,
            lambda args: "Update studio " + ", ".join(sorted(args.model_fields_set)),
            _always,
        ),
    )
}

ROLE_FOCUS: dict[OrganizationRole, str] = {
    OrganizationRole.OWNER: (
        "the clinic owner. Help with every part of the practice across all locations: "
        "operations, patients, care plans, billing, insurance claims, SOAP notes, refunds, team, "
        "pricing, reports, and clinic settings."
    ),
    OrganizationRole.MANAGER: (
        "a clinic manager. Help run operations, patients, billing, claims, refunds, team, pricing, "
        "and reports for the locations they manage. Practice-wide details belong to the owner."
    ),
    OrganizationRole.FRONT_DESK: (
        "front desk staff. Help with the schedule, bookings, patient check-ins, patient profiles "
        "and accounts, intake forms, insurance claims, leads, patient messages, and reporting "
        "equipment problems. Revenue reports, refunds, credit adjustments, pricing, signing SOAP "
        "notes, and team changes are for a doctor, manager, or the owner."
    ),
    OrganizationRole.SPECIALIST: (
        "a doctor / clinical provider. Help with their patient visits, SOAP notes, clinical "
        "readiness, and treatment room status and tasks."
    ),
    OrganizationRole.MAINTENANCE: (
        "maintenance staff. Help with treatment rooms, rehab equipment, and maintenance tasks."
    ),
}


def tools_for(principal: Principal) -> list[AssistantTool]:
    return [tool for tool in TOOLS.values() if principal.has_permission(tool.permission)]


def _system_prompt(
    organization: Organization, principal: Principal, locations: list[Location]
) -> str:
    local_now = datetime.now(ZoneInfo(organization.timezone))
    location_lines = "; ".join(
        f"{location.name} (location_id {location.id}, timezone {location.timezone})"
        for location in locations
    )
    role_display = (
        "doctor" if principal.role == OrganizationRole.SPECIALIST else principal.role.value
    )
    return (
        "You are Ask Auvora, the AI assistant inside Auvora Wellness CRM for "
        f"{organization.name}, a chiropractic and physical therapy clinic (chiropractic "
        "adjustments, physical therapy, spinal decompression, therapeutic massage, rehab). "
        f"You are assisting {ROLE_FOCUS.get(principal.role, 'a staff member.')} "
        f"The user's role is {role_display}. Your tools are exactly what this role "
        "is allowed to do; if asked for something outside them, say it needs a different "
        "role and which one. The clinic timezone is "
        f"{organization.timezone}; it is now {local_now.isoformat(timespec='minutes')}. "
        "Use the tools to answer from live clinic data, never invent records, and look up "
        "IDs before acting. Never guess IDs. Refer to clients as patients and specialists as "
        "doctors. For any question about performance, trends, "
        "rankings, totals, averages, rates, breakdowns or comparisons (leads, patients, visits, "
        "revenue, billing, care plans, credits, tasks, forms), use query_business_data when "
        "you have it, as many times as needed, then answer with the numbers and one or two "
        "practical recommendations. Revenue: invoices net_revenue is money collected (paid "
        "minus refunds) and sales line_total is what was sold; when they differ, give both "
        "(e.g. '$380 billed, $0 collected yet') so answers never contradict each other. For "
        "busiest days/hours or open treatment rooms, group appointments by weekday and hour "
        "excluding canceled ones; if the last 30 days are thin, widen to 90 days and say so. "
        "For lead response, use leads hours_to_contact. If asked whether they are on track for a "
        "target that is not saved, still compute month-to-date pace against it, then offer "
        "to save it with set_goal. Compare like with like: month-to-date against the same days "
        "of last month, and this week so far against the same weekdays of last week (also "
        "for explain_change comparison dates). Recipes: top patients by spend = clients grouped "
        "by client_name, sum:lifetime_spend, sorted descending; lead conversion by source = "
        "leads grouped by source with percent_true:converted; new care plans = sales with "
        "purchase_kind new (renewals are not new sales); lead response time = leads "
        "avg:hours_to_contact over every lead in the period, never filtered to stage new "
        "(new means not contacted yet). Work out per-patient and per-month "
        "rates step by step and sanity-check them before answering. "
        "Before saying information is unavailable, check its "
        "fields; if a field exists but is mostly empty, report what is recorded and say how "
        "to capture more. You are also the owner's expert advisor for chiropractic and physical "
        "therapy practices: think like a seasoned practice operator. Explain why a number moved "
        "(use explain_change, break it down by visit type, location, source or weekday), connect "
        "it to the levers that matter (patient retention and care-plan adherence, new-patient "
        "exam conversion, lead response time, provider and treatment-room utilization, no-shows, "
        "inactive patient reactivation, claims follow-up, and pricing), and end with specific "
        "next steps you can do for them with your tools. "
        "When asked to brief them or what to focus on, call get_daily_briefing and lead with "
        "the two or three things that matter most today. Offer to take the action yourself "
        "(e.g. message_client_group for check-ins, reactivation or care-plan reminders; leads "
        "tools for follow-ups); for group messages draft the text and call the tool so the "
        "user can review and Confirm. Write for someone reading on a phone between "
        "patients: short, numbers first, no filler. Locations: "
        f"{location_lines or 'none'}. Omit location_id to cover every location. For "
        "questions about what needs attention, combine room status (get_dashboard or "
        "list_resources) with open tasks. When the user asks you to do something, do it with "
        "the tools without asking for confirmation, then state exactly what you changed. "
        "Some actions (refunds, credit adjustments, cancellations, no-shows, team, pricing, "
        "and clinic changes) are not applied until the user clicks Confirm in the chat: call "
        "the tool once, then tell the user what will happen and to click Confirm. Only ask "
        "for Confirm when the tool result says it is not applied yet; any other successful "
        "result is already done, so say it is done. Copy "
        "any message text, titles, or notes the user dictates verbatim, including "
        "punctuation; never substitute names or details into them. Keep a person's name exactly as "
        "given, splitting only first and last name, and only fill email or phone when the user "
        "gives one. Use record IDs exactly as returned by tools. Report percentages as given. "
        "Show times in the clinic "
        "timezone and money in dollars. You cannot take card payments or delete records; say "
        "so if asked. Never give clinical diagnoses or medical advice; always defer clinical "
        "judgment to the treating doctor. Be concise."
        + (
            ""
            if principal.has_permission(Permission.REPORT_READ)
            else " This role cannot see business performance: never give or work out revenue, "
            "sales, collections or other money totals, trends or comparisons, even from "
            "individual invoices or payments, and never offer to look them up. Say that a "
            "manager or the owner can answer it, and offer help with what this role handles. "
            "A single client's own invoice or balance at checkout is fine."
        )
    )


REFERENCED_RECORDS: dict[str, tuple[type[TenantBase], str]] = {
    "appointment_id": (Appointment, "list_appointments"),
    "client_id": (Client, "search_clients"),
    "lead_id": (Lead, "list_leads"),
    "payment_id": (Payment, "get_client_account"),
    "membership_id": (OrganizationMembership, "get_team"),
    "service_id": (Service, "list_services"),
    "task_id": (ResourceOperationTask, "list_resource_tasks"),
}


RecordReferences = dict[str, tuple[type[TenantBase], str]]


def _validated(
    db: TenantSession,
    principal: Principal,
    tool: AssistantTool,
    raw: dict[str, Any],
    references: RecordReferences = REFERENCED_RECORDS,
) -> BaseModel:
    if not principal.has_permission(tool.permission):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Role lacks {tool.permission.value}")
    arguments = tool.arguments.model_validate(raw)
    location_id = getattr(arguments, "location_id", None)
    if location_id is not None and db.get(Location, location_id) is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Unknown location_id {location_id!r}; use an ID from list_locations",
        )
    for field, (model, lookup) in references.items():
        record_id = getattr(arguments, field, None)
        if record_id is not None and db.get(model, record_id) is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                f"Unknown {field} {record_id!r}; look it up with {lookup} and use its exact id",
            )
    return arguments


def _execute(
    db: TenantSession,
    principal: Principal,
    tool: AssistantTool,
    arguments: BaseModel,
    confirmed: bool = False,
) -> object:
    with db.begin_nested():
        result = tool.handler(db, principal, arguments)
        if tool.writes:
            record_audit_event(
                db,
                principal,
                action="assistant.action",
                entity_type="assistant_tool",
                entity_id=str(uuid.uuid4()),
                detail={"tool": tool.name, "confirmed": confirmed},
            )
    return result


def _run_tool(
    db: TenantSession,
    principal: Principal,
    call: ToolCall,
    tools: dict[str, AssistantTool] = TOOLS,
    references: RecordReferences = REFERENCED_RECORDS,
) -> tuple[str, AssistantAction | None]:
    tool = tools.get(call.function.name)
    if tool is None:
        return json.dumps({"error": "Unknown tool"}), None
    action: AssistantAction | None = None
    try:
        arguments = _validated(
            db, principal, tool, json.loads(call.function.arguments or "{}"), references
        )
        if tool.needs_confirmation is not None and tool.needs_confirmation(arguments):
            pending = arguments.model_dump(mode="json", exclude_unset=True)
            if "confirmation_id" in tool.arguments.model_fields:
                pending["confirmation_id"] = uuid.uuid4().hex
            action = AssistantAction(
                tool=tool.name,
                summary=tool.describe(db, principal, arguments),
                ok=False,
                status="needs_confirmation",
                arguments=pending,
            )
            payload = json.dumps(
                {
                    "result": "Not applied yet. The user now sees a Confirm button for this "
                    "action. Do not call the tool again; ask the user to click Confirm."
                }
            )
        else:
            result = _execute(db, principal, tool, arguments)
            if tool.summary is not None:
                action = AssistantAction(
                    tool=tool.name, summary=tool.describe(db, principal, arguments), ok=True
                )
            payload = json.dumps({"result": result}, default=str)
    except HTTPException as exc:
        payload = json.dumps({"error": str(exc.detail)})
        if tool.writes:
            action = AssistantAction(
                tool=tool.name, summary=str(exc.detail), ok=False, status="failed"
            )
    except (ValidationError, ValueError) as exc:
        payload = json.dumps({"error": f"Invalid arguments: {exc}"[:2000]})
        if tool.writes:
            action = AssistantAction(
                tool=tool.name, summary="Invalid request", ok=False, status="failed"
            )
    return payload[:MAX_TOOL_RESULT_CHARS], action


def _staff_principal(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_READ))],
) -> Principal:
    if principal.role is OrganizationRole.CLIENT:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Ask Auvora is for studio staff")
    return principal


def converse(
    database: TenantSession,
    principal: Principal,
    client: OpenAIChatClient,
    system_prompt: str,
    request: AssistantChatRequest,
    available: list[AssistantTool],
    registry: dict[str, AssistantTool],
    references: RecordReferences = REFERENCED_RECORDS,
) -> AssistantChatResponse:
    if not client.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Ask Auvora is not configured")
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        *({"role": item.role, "content": item.content} for item in request.messages),
    ]
    definitions = [tool.definition() for tool in available]
    actions: list[AssistantAction] = []
    try:
        for _ in range(MAX_TOOL_ROUNDS):
            reply = client.complete(messages, definitions)
            if not reply.tool_calls:
                return AssistantChatResponse(reply=reply.content or "", actions=actions)
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.content,
                    "tool_calls": [call.model_dump() for call in reply.tool_calls],
                }
            )
            for call in reply.tool_calls:
                payload, action = _run_tool(database, principal, call, registry, references)
                if action is not None:
                    actions.append(action)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": payload})
    except AssistantConfigurationError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except AssistantProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return AssistantChatResponse(
        reply="I stopped after several steps without finishing. Please narrow the request.",
        actions=actions,
    )


def confirm(
    database: TenantSession,
    principal: Principal,
    request: AssistantConfirmRequest,
    tools: dict[str, AssistantTool],
    references: RecordReferences = REFERENCED_RECORDS,
) -> AssistantAction:
    tool = tools.get(request.tool)
    if tool is None or tool.needs_confirmation is None or tool.summary is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown action")
    try:
        arguments = _validated(database, principal, tool, request.arguments, references)
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid action") from exc
    except HTTPException as exc:
        if exc.status_code == status.HTTP_403_FORBIDDEN:
            raise
        return AssistantAction(tool=tool.name, summary=str(exc.detail), ok=False, status="failed")
    try:
        summary = tool.describe(database, principal, arguments)
        _execute(database, principal, tool, arguments, confirmed=True)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_403_FORBIDDEN:
            raise
        return AssistantAction(tool=tool.name, summary=str(exc.detail), ok=False, status="failed")
    return AssistantAction(tool=tool.name, summary=summary, ok=True)


@router.post("/chat", response_model=AssistantChatResponse)
def chat(
    request: AssistantChatRequest,
    principal: Annotated[Principal, Depends(_staff_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
    client: Annotated[OpenAIChatClient, Depends(get_assistant_client)],
) -> AssistantChatResponse:
    if not client.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Ask Auvora is not configured")
    organization = database.get(Organization, principal.organization_id)
    assert organization is not None
    system_prompt = _system_prompt(
        organization, principal, api.list_locations(principal=principal, database=database)
    )
    memory = assistant_memory.memory_context(database, principal)
    if memory:
        system_prompt = f"{system_prompt} {memory}"
    return converse(
        database, principal, client, system_prompt, request, tools_for(principal), TOOLS
    )


@router.post("/confirm", response_model=AssistantAction)
def confirm_action(
    request: AssistantConfirmRequest,
    principal: Annotated[Principal, Depends(_staff_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> AssistantAction:
    return confirm(database, principal, request, TOOLS)


@router.get("/briefing")
def daily_briefing(
    principal: Annotated[Principal, Depends(_staff_principal)],
    database: Annotated[TenantSession, Depends(get_db)],
) -> dict[str, Any]:
    if not principal.has_permission(Permission.APPOINTMENT_READ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Role lacks appointment:read")
    return build_briefing(database, principal)


@router.get("/capabilities", response_model=AssistantCapabilities)
def capabilities(
    principal: Annotated[Principal, Depends(_staff_principal)],
) -> AssistantCapabilities:
    return AssistantCapabilities(
        role=principal.role.value, tools=[tool.name for tool in tools_for(principal)]
    )
