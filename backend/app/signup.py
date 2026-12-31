"""Self-serve studio sign-up and the owner's getting-started checklist."""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import Select, func, select, text

from . import dependencies
from .auth import VerifiedIdentity
from .authorization import Permission
from .database import TenantSession, bind_session_to_organization
from .dependencies import Principal, get_db, get_identity, require_permission
from .models import (
    Location,
    LocationHours,
    MembershipPlan,
    Modality,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    PackageOffer,
    Resource,
    Service,
    StaffInvitation,
    StaffProfile,
    UserAccount,
    generate_id,
)
from .studio_settings import DEFAULT_CLOSES_AT, DEFAULT_OPENS_AT, _validate_timezone
from .team import ClerkInvitations, get_clerk_invitations

router = APIRouter(prefix="/api/v1/signup", tags=["signup"])

MAX_STUDIOS_PER_USER = 3
DEFAULT_MODALITIES = (
    ("chiropractic", "Chiropractic", "#0D9488"),
    ("physical_therapy", "Physical therapy", "#2F80ED"),
    ("decompression", "Spinal decompression", "#9B51E0"),
    ("massage", "Therapeutic massage", "#10B981"),
    ("rehab", "Rehabilitation", "#F2994A"),
)


class StudioSignup(BaseModel):
    studio_name: str = Field(min_length=2, max_length=200)
    location_name: str = Field(default="", max_length=200)
    timezone: str = Field(default="America/New_York", max_length=64)


class StudioSignupResponse(BaseModel):
    organization_id: str
    clerk_organization_id: str | None
    slug: str


class SetupStep(BaseModel):
    key: str
    title: str
    detail: str
    path: str
    done: bool


class SetupStatus(BaseModel):
    organization_id: str
    steps: list[SetupStep]
    complete: bool


def _slugify(name: str, fallback: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:100] or fallback


def _unique_organization_slug(session: TenantSession, name: str) -> str:
    base = _slugify(name, "studio")
    slug, suffix = base, 2
    while session.execute(select(Organization.id).where(Organization.slug == slug)).first():
        slug, suffix = f"{base}-{suffix}", suffix + 1
    return slug


@router.post("/studio", response_model=StudioSignupResponse, status_code=201)
def create_studio(
    request: StudioSignup,
    identity: Annotated[VerifiedIdentity, Depends(get_identity)],
    clerk: Annotated[ClerkInvitations, Depends(get_clerk_invitations)],
) -> StudioSignupResponse:
    """Create a new studio with the signed-in person as its owner."""
    studio_name = request.studio_name.strip()
    location_name = request.location_name.strip() or studio_name
    if len(studio_name) < 2:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Enter your studio's name")
    timezone_name = _validate_timezone(request.timezone.strip())
    if not identity.development and not clerk.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Studio sign-up is not configured")

    session = dependencies.SessionLocal()
    clerk_organization_id: str | None = None
    try:
        if session.get_bind().dialect.name == "postgresql":
            locked = session.execute(
                text("SELECT pg_try_advisory_xact_lock(hashtext(:key))"),
                {"key": f"studio-signup:{identity.clerk_user_id}"},
            ).scalar_one()
            if not locked:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "Your studio is already being created. Please wait a moment.",
                )
        created = session.execute(
            select(func.count())
            .select_from(Organization)
            .where(Organization.created_by_clerk_user_id == identity.clerk_user_id)
        ).scalar_one()
        if created >= MAX_STUDIOS_PER_USER:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "You've reached the limit of studios for one account. Contact Auvora support.",
            )
        if not identity.development:
            clerk_organization_id = clerk.create_organization(studio_name, identity.clerk_user_id)

        organization = Organization(
            id=generate_id("org"),
            name=studio_name,
            slug=_unique_organization_slug(session, studio_name),
            clerk_organization_id=clerk_organization_id,
            created_by_clerk_user_id=identity.clerk_user_id,
            timezone=timezone_name,
        )
        session.add(organization)
        session.flush()
        bind_session_to_organization(session, organization.id)

        user = session.execute(
            select(UserAccount).where(UserAccount.clerk_user_id == identity.clerk_user_id)
        ).scalar_one_or_none()
        if user is None:
            user = UserAccount(
                id=generate_id("user"),
                clerk_user_id=identity.clerk_user_id,
                email=identity.email.strip().lower(),
                full_name=identity.full_name.strip(),
            )
            session.add(user)
            session.flush()
        for key, name, color in DEFAULT_MODALITIES:
            session.add(
                Modality(
                    id=generate_id("mod"),
                    organization_id=organization.id,
                    key=key,
                    name=name,
                    accent_color=color,
                )
            )
        session.add(
            OrganizationMembership(
                id=generate_id("membership"),
                organization_id=organization.id,
                user_id=user.id,
                role=OrganizationRole.OWNER,
            )
        )
        location = Location(
            id=generate_id("loc"),
            organization_id=organization.id,
            name=location_name,
            slug=_slugify(location_name, "main"),
            timezone=timezone_name,
        )
        session.add(location)
        session.flush()
        for day in range(7):
            session.add(
                LocationHours(
                    id=generate_id("hours"),
                    organization_id=organization.id,
                    location_id=location.id,
                    day_of_week=day,
                    closed=False,
                    opens_at=DEFAULT_OPENS_AT,
                    closes_at=DEFAULT_CLOSES_AT,
                )
            )
        session.add(
            StaffProfile(
                id=generate_id("staff"),
                organization_id=organization.id,
                location_id=location.id,
                user_id=user.id,
                display_name=user.full_name or user.email or "Owner",
            )
        )
        session.commit()
        return StudioSignupResponse(
            organization_id=organization.id,
            clerk_organization_id=clerk_organization_id,
            slug=organization.slug,
        )
    except Exception:
        session.rollback()
        if clerk_organization_id:
            clerk.delete_organization(clerk_organization_id)
        raise
    finally:
        session.close()


@router.get("/setup", response_model=SetupStatus)
def setup_status(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> SetupStatus:
    """What a new studio still needs before it can take bookings and payments."""

    def exists(statement: Select[Any]) -> bool:
        return database.execute(statement.limit(1)).first() is not None

    organization = database.get(Organization, principal.organization_id)
    team_members = database.execute(
        select(func.count())
        .select_from(OrganizationMembership)
        .where(OrganizationMembership.role != OrganizationRole.CLIENT)
    ).scalar_one()
    steps = [
        SetupStep(
            key="location",
            title="Add your address and hours",
            detail="Clients see these when they book.",
            path="/settings",
            done=exists(select(Location.id).where(Location.address_line1 != "")),
        ),
        SetupStep(
            key="rooms",
            title="Add your rooms and equipment",
            detail="Saunas, cold plunges, float pods, compression and more.",
            path="/resources",
            done=exists(select(Resource.id)),
        ),
        SetupStep(
            key="services",
            title="Add services and prices",
            detail="What clients can book, how long it takes and what it costs.",
            path="/resources",
            done=exists(select(Service.id)),
        ),
        SetupStep(
            key="offers",
            title="Create memberships or packages",
            detail="Monthly memberships and session packs to sell.",
            path="/sales",
            done=exists(select(MembershipPlan.id)) or exists(select(PackageOffer.id)),
        ),
        SetupStep(
            key="team",
            title="Invite your team",
            detail="Managers, front desk and specialists each get the right access.",
            path="/team",
            done=team_members > 1
            or exists(select(StaffInvitation.id).where(StaffInvitation.status != "revoked")),
        ),
        SetupStep(
            key="payments",
            title="Turn on card payments",
            detail="Connect Stripe to take cards online and at the desk.",
            path="/settings",
            done=bool(organization and organization.stripe_charges_enabled),
        ),
    ]
    return SetupStatus(
        organization_id=principal.organization_id,
        steps=steps,
        complete=all(step.done for step in steps),
    )
