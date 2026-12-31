"""Team management: staff roster, invitations, and role and location assignment."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .audit import record_audit_event
from .authorization import Permission, role_sees_all_locations
from .config import Settings
from .database import TenantSession
from .dependencies import Principal, get_db, get_settings_dependency, require_permission
from .models import (
    Location,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    StaffInvitation,
    StaffProfile,
    UserAccount,
    generate_id,
)

router = APIRouter(prefix="/api/v1/team", tags=["team"])


class TeamMemberResponse(BaseModel):
    membership_id: str
    user_id: str
    full_name: str
    email: str
    role: OrganizationRole
    active: bool
    location_ids: list[str]


class StaffInvitationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    full_name: str
    role: OrganizationRole
    location_ids: list[str]
    status: str
    created_at: datetime


class TeamResponse(BaseModel):
    members: list[TeamMemberResponse]
    invitations: list[StaffInvitationResponse]


class StaffInvitationCreate(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    full_name: str = Field(default="", max_length=200)
    role: OrganizationRole
    location_ids: list[str] = Field(default_factory=list)


class TeamMemberUpdate(BaseModel):
    role: OrganizationRole | None = None
    active: bool | None = None
    location_ids: list[str] | None = None


class ClerkInvitations:
    """Sends Clerk organization invitations so invitees can sign in to the studio."""

    def __init__(self, settings: Settings) -> None:
        self._secret_key = settings.clerk_secret_key
        self._api_base = settings.clerk_api_base.rstrip("/")
        self._redirect_url = settings.allowed_origins.split(",")[0].strip()

    @property
    def configured(self) -> bool:
        return bool(self._secret_key)

    def _post(self, path: str, body: dict[str, object]) -> httpx.Response:
        return httpx.post(
            f"{self._api_base}{path}",
            headers={"Authorization": f"Bearer {self._secret_key}"},
            json=body,
            timeout=15,
        )

    def invite(self, clerk_organization_id: str, email: str, role: OrganizationRole) -> str:
        clerk_role = "org:admin" if role_sees_all_locations(role) else "org:member"
        response = self._post(
            f"/v1/organizations/{clerk_organization_id}/invitations",
            {"email_address": email, "role": clerk_role, "redirect_url": self._redirect_url},
        )
        if response.status_code >= 400:
            try:
                detail = response.json()["errors"][0]["long_message"]
            except (ValueError, KeyError, IndexError, TypeError):
                detail = f"status {response.status_code}"
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, f"The invitation email could not be sent: {detail}"
            )
        return str(response.json()["id"])

    def create_organization(self, name: str, created_by: str) -> str:
        response = self._post("/v1/organizations", {"name": name, "created_by": created_by})
        if response.status_code >= 400:
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY, "The studio could not be created. Please try again."
            )
        return str(response.json()["id"])

    def delete_organization(self, clerk_organization_id: str) -> None:
        httpx.delete(
            f"{self._api_base}/v1/organizations/{clerk_organization_id}",
            headers={"Authorization": f"Bearer {self._secret_key}"},
            timeout=15,
        )

    def revoke(self, clerk_organization_id: str, invitation_id: str) -> None:
        self._post(
            f"/v1/organizations/{clerk_organization_id}/invitations/{invitation_id}/revoke", {}
        )


def get_clerk_invitations(
    settings: Annotated[Settings, Depends(get_settings_dependency)],
) -> ClerkInvitations:
    return ClerkInvitations(settings)


def _validate_assignment(
    database: TenantSession,
    principal: Principal,
    role: OrganizationRole,
    location_ids: list[str],
) -> None:
    if role == OrganizationRole.CLIENT:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose a staff role")
    if role == OrganizationRole.OWNER and principal.role != OrganizationRole.OWNER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can grant the owner role")
    if any(database.get(Location, location_id) is None for location_id in location_ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown location")
    if not location_ids and not role_sees_all_locations(role):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose at least one location for this role"
        )


def _active_location_ids(database: TenantSession, user_id: str) -> list[str]:
    return sorted(
        database.execute(
            select(StaffProfile.location_id).where(
                StaffProfile.user_id == user_id, StaffProfile.active.is_(True)
            )
        ).scalars()
    )


def _member_response(
    database: TenantSession, membership: OrganizationMembership, user: UserAccount
) -> TeamMemberResponse:
    return TeamMemberResponse(
        membership_id=membership.id,
        user_id=user.id,
        full_name=user.full_name,
        email=user.email,
        role=membership.role,
        active=membership.active,
        location_ids=_active_location_ids(database, user.id),
    )


@router.get("", response_model=TeamResponse)
def get_team(
    _principal: Annotated[Principal, Depends(require_permission(Permission.STAFF_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> TeamResponse:
    rows = database.execute(
        select(OrganizationMembership, UserAccount)
        .join(UserAccount, UserAccount.id == OrganizationMembership.user_id)
        .where(OrganizationMembership.role != OrganizationRole.CLIENT)
        .order_by(UserAccount.full_name, UserAccount.email)
    ).all()
    invitations = database.execute(
        select(StaffInvitation)
        .where(StaffInvitation.status == "pending")
        .order_by(StaffInvitation.created_at.desc())
    ).scalars()
    return TeamResponse(
        members=[_member_response(database, membership, user) for membership, user in rows],
        invitations=[StaffInvitationResponse.model_validate(item) for item in invitations],
    )


@router.post("/invitations", response_model=StaffInvitationResponse, status_code=201)
def invite_staff(
    request: StaffInvitationCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.STAFF_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
    clerk: Annotated[ClerkInvitations, Depends(get_clerk_invitations)],
) -> StaffInvitation:
    email = request.email.strip().lower()
    location_ids = sorted(set(request.location_ids))
    _validate_assignment(database, principal, request.role, location_ids)
    existing_member = database.execute(
        select(OrganizationMembership.id)
        .join(UserAccount, UserAccount.id == OrganizationMembership.user_id)
        .where(UserAccount.email == email, OrganizationMembership.role != OrganizationRole.CLIENT)
    ).first()
    if existing_member is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This person is already on the team")

    organization = database.get(Organization, principal.organization_id)
    clerk_invitation_id = ""
    if clerk.configured and organization is not None and organization.clerk_organization_id:
        clerk_invitation_id = clerk.invite(organization.clerk_organization_id, email, request.role)
    elif not principal.development:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Staff invitations are not configured"
        )

    invitation = database.execute(
        select(StaffInvitation).where(StaffInvitation.email == email)
    ).scalar_one_or_none()
    if invitation is None:
        invitation = StaffInvitation(
            id=generate_id("invite"), organization_id=principal.organization_id, email=email
        )
        database.add(invitation)
    invitation.full_name = request.full_name.strip()
    invitation.role = request.role.value
    invitation.location_ids = location_ids
    invitation.status = "pending"
    invitation.clerk_invitation_id = clerk_invitation_id
    invitation.invited_by_user_id = principal.user_id
    invitation.created_at = datetime.now(timezone.utc)
    invitation.accepted_at = None
    database.flush()
    record_audit_event(
        database,
        principal,
        action="staff.invite",
        entity_type="staff_invitation",
        entity_id=invitation.id,
        detail={"role": request.role.value, "location_ids": location_ids},
    )
    return invitation


@router.delete("/invitations/{invitation_id}", status_code=204)
def revoke_invitation(
    invitation_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.STAFF_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
    clerk: Annotated[ClerkInvitations, Depends(get_clerk_invitations)],
) -> Response:
    invitation = database.get(StaffInvitation, invitation_id)
    if invitation is None or invitation.status != "pending":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found")
    organization = database.get(Organization, principal.organization_id)
    if (
        clerk.configured
        and invitation.clerk_invitation_id
        and organization is not None
        and organization.clerk_organization_id
    ):
        clerk.revoke(organization.clerk_organization_id, invitation.clerk_invitation_id)
    invitation.status = "revoked"
    record_audit_event(
        database,
        principal,
        action="staff.invite_revoke",
        entity_type="staff_invitation",
        entity_id=invitation.id,
    )
    return Response(status_code=204)


@router.patch("/members/{membership_id}", response_model=TeamMemberResponse)
def update_member(
    membership_id: str,
    request: TeamMemberUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.STAFF_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> TeamMemberResponse:
    membership = database.get(OrganizationMembership, membership_id)
    if membership is None or membership.role == OrganizationRole.CLIENT:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Team member not found")
    user = database.get(UserAccount, membership.user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Team member not found")
    if membership.user_id == principal.user_id and (
        (request.role is not None and request.role != membership.role) or request.active is False
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "You can't change your own role or deactivate yourself"
        )
    if membership.role == OrganizationRole.OWNER and principal.role != OrganizationRole.OWNER:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only owners can change an owner")

    role = request.role or membership.role
    location_ids = (
        sorted(set(request.location_ids))
        if request.location_ids is not None
        else _active_location_ids(database, user.id)
    )
    _validate_assignment(database, principal, role, location_ids)
    membership.role = role
    if request.active is not None:
        membership.active = request.active
    if request.location_ids is not None:
        profiles = {
            profile.location_id: profile
            for profile in database.execute(
                select(StaffProfile).where(StaffProfile.user_id == user.id)
            ).scalars()
        }
        for location_id, profile in profiles.items():
            profile.active = location_id in location_ids
        for location_id in location_ids:
            if location_id not in profiles:
                database.add(
                    StaffProfile(
                        id=generate_id("staff"),
                        organization_id=principal.organization_id,
                        location_id=location_id,
                        user_id=user.id,
                        display_name=user.full_name or user.email,
                    )
                )
    database.flush()
    record_audit_event(
        database,
        principal,
        action="staff.update",
        entity_type="organization_membership",
        entity_id=membership.id,
        detail={"fields": sorted(request.model_fields_set)},
    )
    return _member_response(database, membership, user)
