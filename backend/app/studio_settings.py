"""Studio settings: organization details, locations, and operating hours."""

from __future__ import annotations

import re
from datetime import time
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from .audit import record_audit_event
from .authorization import Permission, role_has_permission
from .billing import card_payments_demo_mode
from .config import get_settings
from .database import TenantSession
from .dependencies import Principal, get_db, require_permission
from .models import Location, LocationHours, Organization, generate_id
from .payments import (
    PaymentConfigurationError,
    PaymentProviderError,
    StripeGateway,
    get_stripe_gateway,
)

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])

DEFAULT_OPENS_AT = time(8, 0)
DEFAULT_CLOSES_AT = time(20, 0)


class OrganizationSettings(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    slug: str
    descriptor: str
    timezone: str


class LocationHoursEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    day_of_week: int = Field(ge=0, le=6)
    closed: bool = False
    opens_at: time = DEFAULT_OPENS_AT
    closes_at: time = DEFAULT_CLOSES_AT


class LocationSettings(BaseModel):
    id: str
    name: str
    slug: str
    timezone: str
    address_line1: str
    address_line2: str
    city: str
    region: str
    postal_code: str
    phone: str
    active: bool
    hours: list[LocationHoursEntry]


class StudioSettingsResponse(BaseModel):
    organization: OrganizationSettings
    locations: list[LocationSettings]
    can_manage_organization: bool
    can_manage_locations: bool


class OrganizationSettingsUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    descriptor: str | None = Field(default=None, max_length=200)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)


class LocationFields(BaseModel):
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    address_line1: str | None = Field(default=None, max_length=200)
    address_line2: str | None = Field(default=None, max_length=200)
    city: str | None = Field(default=None, max_length=120)
    region: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=32)
    phone: str | None = Field(default=None, max_length=40)


class LocationSettingsCreate(LocationFields):
    name: str = Field(min_length=1, max_length=200)


class LocationSettingsUpdate(LocationFields):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    active: bool | None = None


class LocationHoursUpdate(BaseModel):
    days: list[LocationHoursEntry] = Field(min_length=7, max_length=7)


def _validate_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"Unknown time zone: {value}"
        ) from exc
    return value


def _hours_for(database: TenantSession, location_id: str) -> list[LocationHoursEntry]:
    stored = {
        row.day_of_week: row
        for row in database.execute(
            select(LocationHours).where(LocationHours.location_id == location_id)
        ).scalars()
    }
    return [
        LocationHoursEntry.model_validate(stored[day])
        if day in stored
        else LocationHoursEntry(day_of_week=day)
        for day in range(7)
    ]


def _location_settings(database: TenantSession, location: Location) -> LocationSettings:
    return LocationSettings(
        id=location.id,
        name=location.name,
        slug=location.slug,
        timezone=location.timezone,
        address_line1=location.address_line1,
        address_line2=location.address_line2,
        city=location.city,
        region=location.region,
        postal_code=location.postal_code,
        phone=location.phone,
        active=location.active,
        hours=_hours_for(database, location.id),
    )


def _managed_location(database: TenantSession, principal: Principal, location_id: str) -> Location:
    location = database.get(Location, location_id)
    if location is None or (
        not principal.all_locations and location_id not in principal.location_ids
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Location not found")
    return location


def _unique_slug(database: TenantSession, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "location"
    existing = set(database.execute(select(Location.slug)).scalars())
    slug, suffix = base, 2
    while slug in existing:
        slug, suffix = f"{base}-{suffix}", suffix + 1
    return slug


def _apply_location_fields(location: Location, request: LocationFields) -> None:
    for field in LocationFields.model_fields:
        value = getattr(request, field)
        if value is None:
            continue
        if field == "timezone":
            value = _validate_timezone(value)
        setattr(location, field, value.strip())


@router.get("", response_model=StudioSettingsResponse)
def get_settings_overview(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> StudioSettingsResponse:
    organization = database.get(Organization, principal.organization_id)
    if organization is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    statement = select(Location).order_by(Location.active.desc(), Location.name)
    if not principal.all_locations:
        statement = statement.where(Location.id.in_(principal.location_ids))
    locations = database.execute(statement).scalars()
    return StudioSettingsResponse(
        organization=OrganizationSettings.model_validate(organization),
        locations=[_location_settings(database, row) for row in locations],
        can_manage_organization=role_has_permission(principal.role, Permission.ORGANIZATION_MANAGE),
        can_manage_locations=role_has_permission(principal.role, Permission.LOCATION_MANAGE),
    )


@router.patch("/organization", response_model=OrganizationSettings)
def update_organization(
    request: OrganizationSettingsUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> Organization:
    organization = database.get(Organization, principal.organization_id)
    if organization is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    if request.name is not None:
        organization.name = request.name.strip()
    if request.descriptor is not None:
        organization.descriptor = request.descriptor.strip()
    if request.timezone is not None:
        organization.timezone = _validate_timezone(request.timezone)
    database.flush()
    record_audit_event(
        database,
        principal,
        action="organization.update",
        entity_type="organization",
        entity_id=organization.id,
        detail={"fields": sorted(request.model_fields_set)},
    )
    return organization


@router.post("/locations", response_model=LocationSettings, status_code=201)
def create_location(
    request: LocationSettingsCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> LocationSettings:
    organization = database.get(Organization, principal.organization_id)
    location = Location(
        id=generate_id("loc"),
        organization_id=principal.organization_id,
        name=request.name.strip(),
        slug=_unique_slug(database, request.name),
        timezone=organization.timezone if organization else "America/New_York",
    )
    _apply_location_fields(location, request)
    database.add(location)
    database.flush()
    for day in range(7):
        database.add(
            LocationHours(
                id=generate_id("hours"),
                organization_id=principal.organization_id,
                location_id=location.id,
                day_of_week=day,
                closed=False,
                opens_at=DEFAULT_OPENS_AT,
                closes_at=DEFAULT_CLOSES_AT,
            )
        )
    database.flush()
    record_audit_event(
        database,
        principal,
        action="location.create",
        entity_type="location",
        entity_id=location.id,
    )
    return _location_settings(database, location)


@router.patch("/locations/{location_id}", response_model=LocationSettings)
def update_location(
    location_id: str,
    request: LocationSettingsUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.LOCATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> LocationSettings:
    location = _managed_location(database, principal, location_id)
    if request.name is not None:
        location.name = request.name.strip()
    _apply_location_fields(location, request)
    if request.active is False and location.active:
        active_count = database.execute(
            select(func.count()).select_from(Location).where(Location.active.is_(True))
        ).scalar_one()
        if active_count <= 1:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "A studio needs at least one open location"
            )
    if request.active is not None:
        location.active = request.active
    database.flush()
    record_audit_event(
        database,
        principal,
        action="location.update",
        entity_type="location",
        entity_id=location.id,
        detail={"fields": sorted(request.model_fields_set)},
    )
    return _location_settings(database, location)


@router.put("/locations/{location_id}/hours", response_model=LocationSettings)
def update_location_hours(
    location_id: str,
    request: LocationHoursUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.LOCATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> LocationSettings:
    location = _managed_location(database, principal, location_id)
    days = {entry.day_of_week: entry for entry in request.days}
    if sorted(days) != list(range(7)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Provide hours for every day")
    for entry in days.values():
        if not entry.closed and entry.closes_at <= entry.opens_at:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "Closing time must be after opening time"
            )
    stored = {
        row.day_of_week: row
        for row in database.execute(
            select(LocationHours).where(LocationHours.location_id == location.id)
        ).scalars()
    }
    for day, entry in days.items():
        row = stored.get(day)
        if row is None:
            row = LocationHours(
                id=generate_id("hours"),
                organization_id=principal.organization_id,
                location_id=location.id,
                day_of_week=day,
            )
            database.add(row)
        row.closed = entry.closed
        row.opens_at = entry.opens_at
        row.closes_at = entry.closes_at
    database.flush()
    record_audit_event(
        database,
        principal,
        action="location.hours_update",
        entity_type="location",
        entity_id=location.id,
    )
    return _location_settings(database, location)


class PaymentSettings(BaseModel):
    platform_configured: bool
    publishable_key: str
    stripe_account_id: str | None
    charges_enabled: bool
    demo_mode: bool = False


class StripeConnectLink(BaseModel):
    url: str


def _payment_settings(organization: Organization, gateway: StripeGateway) -> PaymentSettings:
    return PaymentSettings(
        platform_configured=gateway.configured,
        publishable_key=get_settings().stripe_publishable_key,
        stripe_account_id=organization.stripe_account_id,
        charges_enabled=organization.stripe_charges_enabled,
        demo_mode=card_payments_demo_mode(),
    )


def _stripe_http_error(error: Exception) -> HTTPException:
    if isinstance(error, PaymentConfigurationError):
        return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(error))
    return HTTPException(status.HTTP_502_BAD_GATEWAY, str(error))


def _organization(database: TenantSession, principal: Principal) -> Organization:
    organization = database.get(Organization, principal.organization_id)
    if organization is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    return organization


@router.get("/payments", response_model=PaymentSettings)
def get_payment_settings(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> PaymentSettings:
    return _payment_settings(_organization(database, principal), get_stripe_gateway())


@router.post("/payments/stripe/connect", response_model=StripeConnectLink)
def connect_stripe_account(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> StripeConnectLink:
    organization = _organization(database, principal)
    gateway = get_stripe_gateway()
    origin = get_settings().cors_origins[0]
    try:
        if not organization.stripe_account_id:
            account = gateway.create_connected_account(
                business_name=organization.name,
                organization_id=organization.id,
                idempotency_key=f"connect_account:{organization.id}",
            )
            organization.stripe_account_id = account.id
            organization.stripe_charges_enabled = account.charges_enabled
            database.flush()
            record_audit_event(
                database,
                principal,
                action="organization.stripe_account.create",
                entity_type="organization",
                entity_id=organization.id,
                detail={"stripe_account_id": account.id},
            )
        url = gateway.create_account_link(
            account_id=organization.stripe_account_id,
            refresh_url=f"{origin}/settings?stripe=refresh",
            return_url=f"{origin}/settings?stripe=return",
        )
    except (PaymentConfigurationError, PaymentProviderError) as error:
        raise _stripe_http_error(error) from error
    return StripeConnectLink(url=url)


@router.post("/payments/stripe/refresh", response_model=PaymentSettings)
def refresh_stripe_account(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> PaymentSettings:
    organization = _organization(database, principal)
    gateway = get_stripe_gateway()
    if organization.stripe_account_id:
        try:
            account = gateway.retrieve_account(organization.stripe_account_id)
        except (PaymentConfigurationError, PaymentProviderError) as error:
            raise _stripe_http_error(error) from error
        if organization.stripe_charges_enabled != account.charges_enabled:
            organization.stripe_charges_enabled = account.charges_enabled
            record_audit_event(
                database,
                principal,
                action="organization.stripe_account.update",
                entity_type="organization",
                entity_id=organization.id,
                detail={"charges_enabled": account.charges_enabled},
            )
        database.flush()
    return _payment_settings(organization, gateway)
