"""Leads: capture prospects, record follow-ups, and convert them into clients."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select

from .api import _normalized_email, _require_location
from .audit import record_audit_event
from .authorization import Permission
from .database import TenantSession
from .dependencies import Principal, get_db, require_permission
from .models import Client, Lead, generate_id

router = APIRouter(prefix="/api/v1/leads", tags=["leads"])

LeadStage = Literal["new", "contacted", "trial_booked", "won", "lost"]
LeadSource = Literal["walk_in", "website", "phone", "referral", "social", "event", "other"]


class LeadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    first_name: str
    last_name: str
    email: str
    phone: str
    postal_code: str = ""
    city: str = ""
    source: LeadSource
    interest: str
    location_id: str | None
    stage: LeadStage
    next_follow_up_on: date | None
    last_contacted_at: datetime | None
    notes: str
    converted_client_id: str | None
    created_at: datetime


class LeadCreate(BaseModel):
    first_name: str = Field(min_length=1, max_length=120)
    last_name: str = Field(default="", max_length=120)
    email: str = Field(default="", max_length=320)
    phone: str = Field(default="", max_length=40)
    postal_code: str = Field(default="", max_length=20)
    city: str = Field(default="", max_length=120)
    source: LeadSource = "walk_in"
    interest: str = Field(default="", max_length=200)
    location_id: str | None = None
    next_follow_up_on: date | None = None
    notes: str = Field(default="", max_length=4000)


class LeadUpdate(BaseModel):
    first_name: str | None = Field(default=None, min_length=1, max_length=120)
    last_name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=40)
    postal_code: str | None = Field(default=None, max_length=20)
    city: str | None = Field(default=None, max_length=120)
    source: LeadSource | None = None
    interest: str | None = Field(default=None, max_length=200)
    location_id: str | None = None
    stage: LeadStage | None = None
    next_follow_up_on: date | None = None


class LeadFollowUp(BaseModel):
    note: str = Field(min_length=1, max_length=2000)
    stage: LeadStage | None = None
    next_follow_up_on: date | None = None


class LeadConversion(BaseModel):
    lead: LeadResponse
    client_id: str
    existing_client: bool


def _require_lead(database: TenantSession, lead_id: str) -> Lead:
    lead = database.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Lead not found")
    return lead


def _require_open(lead: Lead) -> None:
    if lead.converted_client_id is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This lead is already a client")


@router.get("", response_model=list[LeadResponse])
def list_leads(
    _principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    query: Annotated[str | None, Query(max_length=200)] = None,
    stage: LeadStage | None = None,
) -> list[Lead]:
    statement = select(Lead)
    if stage is not None:
        statement = statement.where(Lead.stage == stage)
    for term in (query or "").split():
        pattern = f"%{term}%"
        statement = statement.where(
            or_(
                Lead.first_name.ilike(pattern),
                Lead.last_name.ilike(pattern),
                Lead.email.ilike(pattern),
                Lead.phone.ilike(pattern),
                Lead.interest.ilike(pattern),
            )
        )
    statement = statement.order_by(
        Lead.next_follow_up_on.is_(None), Lead.next_follow_up_on, Lead.created_at.desc()
    ).limit(500)
    return list(database.execute(statement).scalars())


@router.post("", response_model=LeadResponse, status_code=201)
def create_lead(
    request: LeadCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Lead:
    if request.location_id is not None:
        _require_location(database, principal, request.location_id)
    lead = Lead(
        id=generate_id("lead"),
        organization_id=principal.organization_id,
        first_name=request.first_name.strip(),
        last_name=request.last_name.strip(),
        email=_normalized_email(request.email),
        phone=request.phone.strip(),
        postal_code=request.postal_code.strip(),
        city=request.city.strip(),
        source=request.source,
        interest=request.interest.strip(),
        location_id=request.location_id,
        stage="new",
        next_follow_up_on=request.next_follow_up_on,
        notes=request.notes.strip(),
    )
    database.add(lead)
    database.flush()
    record_audit_event(
        database,
        principal,
        action="lead.create",
        entity_type="lead",
        entity_id=lead.id,
        detail={"source": lead.source},
    )
    return lead


@router.patch("/{lead_id}", response_model=LeadResponse)
def update_lead(
    lead_id: str,
    request: LeadUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Lead:
    lead = _require_lead(database, lead_id)
    fields = request.model_fields_set
    if "location_id" in fields and request.location_id is not None:
        _require_location(database, principal, request.location_id)
    if request.stage == "won" and lead.converted_client_id is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Use Convert to client to mark a lead as won"
        )
    for field in fields:
        value = getattr(request, field)
        if field in {"first_name", "stage", "source", "postal_code", "city"} and value is None:
            continue
        if isinstance(value, str):
            value = _normalized_email(value) if field == "email" else value.strip()
        setattr(lead, field, value)
    database.flush()
    record_audit_event(
        database,
        principal,
        action="lead.update",
        entity_type="lead",
        entity_id=lead.id,
        detail={"fields": sorted(fields)},
    )
    return lead


@router.post("/{lead_id}/follow-ups", response_model=LeadResponse)
def record_follow_up(
    lead_id: str,
    request: LeadFollowUp,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Lead:
    lead = _require_lead(database, lead_id)
    _require_open(lead)
    if request.stage == "won":
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Use Convert to client to mark a lead as won"
        )
    now = datetime.now(timezone.utc)
    entry = f"[{now:%Y-%m-%d}] {request.note.strip()}"
    lead.notes = f"{entry}\n{lead.notes}".strip()
    lead.last_contacted_at = now
    lead.next_follow_up_on = request.next_follow_up_on
    if request.stage is not None:
        lead.stage = request.stage
    elif lead.stage == "new":
        lead.stage = "contacted"
    database.flush()
    record_audit_event(
        database,
        principal,
        action="lead.follow_up",
        entity_type="lead",
        entity_id=lead.id,
        detail={"stage": lead.stage},
    )
    return lead


@router.post("/{lead_id}/convert", response_model=LeadConversion)
def convert_lead(
    lead_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.CLIENT_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> LeadConversion:
    lead = _require_lead(database, lead_id)
    _require_open(lead)
    if len(lead.email) < 3 or "@" not in lead.email:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Add an email address before converting"
        )
    if not lead.last_name:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Add a last name before converting"
        )
    client = database.execute(select(Client).where(Client.email == lead.email)).scalar_one_or_none()
    existing = client is not None
    if client is None:
        client = Client(
            id=generate_id("client"),
            organization_id=principal.organization_id,
            first_name=lead.first_name,
            last_name=lead.last_name,
            email=lead.email,
            phone=lead.phone,
            postal_code=lead.postal_code,
            city=lead.city,
            home_location_id=lead.location_id,
            notes=f"Converted from lead ({lead.source.replace('_', ' ')}). {lead.interest}".strip(),
        )
        database.add(client)
        database.flush()
        record_audit_event(
            database,
            principal,
            action="client.create",
            entity_type="client",
            entity_id=client.id,
            detail={"lead_id": lead.id},
        )
    lead.converted_client_id = client.id
    lead.stage = "won"
    lead.next_follow_up_on = None
    database.flush()
    record_audit_event(
        database,
        principal,
        action="lead.convert",
        entity_type="lead",
        entity_id=lead.id,
        detail={"client_id": client.id, "existing_client": existing},
    )
    return LeadConversion(
        lead=LeadResponse.model_validate(lead), client_id=client.id, existing_client=existing
    )
