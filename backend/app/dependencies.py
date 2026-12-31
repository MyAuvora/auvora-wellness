"""FastAPI dependencies for authentication, tenant resolution, and authorization."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import AuthenticationError, VerifiedIdentity, development_identity, verify_bearer_token
from .authorization import Permission, permissions_for, role_sees_all_locations
from .config import Settings, get_settings
from .database import SessionLocal, TenantSession, bind_session_to_organization
from .models import (
    Client,
    ClientAccount,
    Location,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    StaffInvitation,
    StaffProfile,
    UserAccount,
    generate_id,
)

DEV_ORGANIZATION_HEADER = "X-Auvora-Dev-Organization"
DEV_ROLE_HEADER = "X-Auvora-Dev-Role"
DEV_USER_HEADER = "X-Auvora-Dev-User"
STUDIO_HEADER = "X-Auvora-Studio"
DEMO_ROLE_HEADER = "X-Auvora-Demo-Role"
DEMO_ROLES = (
    OrganizationRole.OWNER,
    OrganizationRole.MANAGER,
    OrganizationRole.FRONT_DESK,
    OrganizationRole.CLIENT,
)


@dataclass(frozen=True)
class Principal:
    """Authenticated caller resolved against local organization data."""

    organization_id: str
    organization_slug: str
    user_id: str | None
    clerk_user_id: str
    role: OrganizationRole
    location_ids: tuple[str, ...]
    all_locations: bool
    development: bool
    client_id: str | None = None
    demo_available: bool = False

    def has_permission(self, permission: Permission) -> bool:
        return permission in permissions_for(self.role)

    def can_access_location(self, location_id: str) -> bool:
        return self.all_locations or location_id in self.location_ids


def get_settings_dependency() -> Settings:
    return get_settings()


async def get_identity(
    request: Request, settings: Annotated[Settings, Depends(get_settings_dependency)]
) -> VerifiedIdentity:
    authorization = request.headers.get("Authorization", "")
    try:
        if authorization.startswith("Bearer "):
            identity = await verify_bearer_token(authorization[7:].strip(), settings)
            if not identity.clerk_organization_id:
                identity = replace(
                    identity, studio_slug=request.headers.get(STUDIO_HEADER, "").strip()
                )
            return identity
        development_organization = request.headers.get(DEV_ORGANIZATION_HEADER, "")
        if development_organization and settings.development_identity_enabled:
            return development_identity(
                development_organization,
                request.headers.get(DEV_ROLE_HEADER, "owner"),
                request.headers.get(DEV_USER_HEADER, ""),
                settings,
            )
    except AuthenticationError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication is required"
    )


def _resolve_organization(session: Session, identity: VerifiedIdentity) -> Organization:
    if identity.clerk_organization_id:
        statement = select(Organization).where(
            Organization.clerk_organization_id == identity.clerk_organization_id
        )
    elif identity.studio_slug:
        statement = select(Organization).where(Organization.slug == identity.studio_slug)
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Open the client portal from your studio's link to choose a studio",
        )
    organization = session.execute(statement).scalar_one_or_none()
    if organization is None and identity.development:
        organization = session.get(Organization, identity.clerk_organization_id)
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Organization is not provisioned"
        )
    if not organization.active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Organization is inactive"
        )
    return organization


def _matching_client(session: Session, organization_id: str, email: str) -> Client | None:
    normalized_email = email.strip().lower()
    if not normalized_email:
        return None
    return session.execute(
        select(Client)
        .where(
            Client.organization_id == organization_id,
            Client.email == normalized_email,
        )
        .with_for_update()
    ).scalar_one_or_none()


def _provision_client_account(
    session: Session,
    organization: Organization,
    identity: VerifiedIdentity,
    user_account: UserAccount | None,
) -> tuple[UserAccount, ClientAccount]:
    client = _matching_client(session, organization.id, identity.email)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No client profile matches the signed-in email address",
        )
    if user_account is None:
        user_account = session.execute(
            select(UserAccount).where(UserAccount.clerk_user_id == identity.clerk_user_id)
        ).scalar_one_or_none()
    existing_client_account = session.execute(
        select(ClientAccount).where(
            ClientAccount.organization_id == organization.id,
            ClientAccount.client_id == client.id,
        )
    ).scalar_one_or_none()
    if existing_client_account is not None and (
        user_account is None or existing_client_account.user_id != user_account.id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Client profile is already linked to another account",
        )

    if user_account is None:
        user_account = UserAccount(
            id=generate_id("user"),
            clerk_user_id=identity.clerk_user_id,
            email=identity.email.strip().lower(),
            full_name=identity.full_name.strip(),
        )
        session.add(user_account)
        session.flush()

    membership = session.execute(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == organization.id,
            OrganizationMembership.user_id == user_account.id,
        )
    ).scalar_one_or_none()
    if membership is None:
        session.add(
            OrganizationMembership(
                id=generate_id("membership"),
                organization_id=organization.id,
                user_id=user_account.id,
                role=OrganizationRole.CLIENT,
            )
        )
    elif not membership.active or membership.role != OrganizationRole.CLIENT:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is not an active client member of this organization",
        )

    client_account = existing_client_account
    if client_account is None:
        client_account = ClientAccount(
            id=generate_id("client_account"),
            organization_id=organization.id,
            client_id=client.id,
            user_id=user_account.id,
        )
        session.add(client_account)
    session.commit()
    return user_account, client_account


def _accept_staff_invitation(
    session: Session,
    organization: Organization,
    identity: VerifiedIdentity,
    user_account: UserAccount | None,
) -> UserAccount | None:
    """Turn a pending staff invitation for the signed-in email into CRM access."""
    email = identity.email.strip().lower()
    if not email:
        return None
    invitation = session.execute(
        select(StaffInvitation).where(
            StaffInvitation.organization_id == organization.id,
            StaffInvitation.email == email,
            StaffInvitation.status == "pending",
        )
    ).scalar_one_or_none()
    if invitation is None:
        return None
    if user_account is None:
        user_account = UserAccount(
            id=generate_id("user"),
            clerk_user_id=identity.clerk_user_id,
            email=email,
            full_name=identity.full_name.strip() or invitation.full_name,
        )
        session.add(user_account)
        session.flush()
    session.add(
        OrganizationMembership(
            id=generate_id("membership"),
            organization_id=organization.id,
            user_id=user_account.id,
            role=OrganizationRole(invitation.role),
        )
    )
    for location_id in invitation.location_ids:
        session.add(
            StaffProfile(
                id=generate_id("staff"),
                organization_id=organization.id,
                location_id=location_id,
                user_id=user_account.id,
                display_name=user_account.full_name or email,
            )
        )
    invitation.status = "accepted"
    invitation.accepted_at = datetime.now(timezone.utc)
    session.commit()
    return user_account


def get_principal(
    identity: Annotated[VerifiedIdentity, Depends(get_identity)],
    request: Request,
    settings: Annotated[Settings, Depends(get_settings_dependency)],
) -> Principal:
    """Resolve the caller's organization, role, and assigned locations.

    The stored membership is authoritative over the token's role claim, so an
    edited Clerk claim cannot escalate a role inside the CRM.
    """
    session = SessionLocal()
    try:
        organization = _resolve_organization(session, identity)
        bind_session_to_organization(session, organization.id)

        user_account = session.execute(
            select(UserAccount).where(UserAccount.clerk_user_id == identity.clerk_user_id)
        ).scalar_one_or_none()
        has_membership = user_account is not None and (
            session.execute(
                select(OrganizationMembership.id).where(
                    OrganizationMembership.organization_id == organization.id,
                    OrganizationMembership.user_id == user_account.id,
                )
            ).first()
            is not None
        )
        if not has_membership and identity.clerk_organization_id:
            user_account = (
                _accept_staff_invitation(session, organization, identity, user_account)
                or user_account
            )

        role = identity.role
        local_user_id: str | None = None
        client_id: str | None = None
        if user_account is not None:
            membership = session.execute(
                select(OrganizationMembership).where(
                    OrganizationMembership.organization_id == organization.id,
                    OrganizationMembership.user_id == user_account.id,
                )
            ).scalar_one_or_none()
            if membership is None and identity.role == OrganizationRole.CLIENT:
                user_account, client_account = _provision_client_account(
                    session, organization, identity, user_account
                )
                membership = session.execute(
                    select(OrganizationMembership).where(
                        OrganizationMembership.organization_id == organization.id,
                        OrganizationMembership.user_id == user_account.id,
                    )
                ).scalar_one()
                client_id = client_account.client_id
            elif membership is None:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="User is not a member of this organization",
                )
            if not membership.active:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN, detail="Membership is inactive"
                )
            if not identity.clerk_organization_id and membership.role != OrganizationRole.CLIENT:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Staff accounts open the studio app, not the client portal",
                )
            local_user_id = membership.user_id
            role = membership.role
            if role == OrganizationRole.CLIENT and client_id is None:
                linked_account = session.execute(
                    select(ClientAccount).where(
                        ClientAccount.organization_id == organization.id,
                        ClientAccount.user_id == user_account.id,
                    )
                ).scalar_one_or_none()
                if linked_account is None:
                    _, linked_account = _provision_client_account(
                        session, organization, identity, user_account
                    )
                client_id = linked_account.client_id
        elif not identity.development and identity.role == OrganizationRole.CLIENT:
            user_account, client_account = _provision_client_account(
                session, organization, identity, None
            )
            local_user_id = user_account.id
            client_id = client_account.client_id
        elif not identity.development:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User is not a member of this organization",
            )
        elif identity.role == OrganizationRole.CLIENT:
            client = _matching_client(session, organization.id, identity.email)
            client_id = client.id if client is not None else None

        location_ids: tuple[str, ...] = ()
        if local_user_id is not None:
            location_ids = tuple(
                session.execute(
                    select(StaffProfile.location_id).where(
                        StaffProfile.organization_id == organization.id,
                        StaffProfile.user_id == local_user_id,
                        StaffProfile.active.is_(True),
                    )
                )
                .scalars()
                .all()
            )

        demo_available = bool(
            settings.demo_organization_slug
            and organization.slug == settings.demo_organization_slug
            and role == OrganizationRole.OWNER
        )
        requested = request.headers.get(DEMO_ROLE_HEADER, "").strip()
        if requested:
            if not demo_available:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Switching roles is only available to owners of the demo studio",
                )
            if requested not in {demo.value for demo in DEMO_ROLES}:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown demo role")
            role = OrganizationRole(requested)
            if role in {OrganizationRole.MANAGER, OrganizationRole.FRONT_DESK}:
                location_ids = tuple(
                    session.execute(select(Location.id).where(Location.active.is_(True)))
                    .scalars()
                    .all()
                )
            if role == OrganizationRole.CLIENT:
                demo_client = session.execute(
                    select(Client.id).order_by(Client.created_at, Client.id).limit(1)
                ).scalar_one_or_none()
                if demo_client is None:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT, "The demo studio has no client to view as"
                    )
                client_id = demo_client

        return Principal(
            organization_id=organization.id,
            organization_slug=organization.slug,
            user_id=local_user_id,
            clerk_user_id=identity.clerk_user_id,
            role=role,
            location_ids=location_ids,
            all_locations=role_sees_all_locations(role),
            development=identity.development,
            client_id=client_id,
            demo_available=demo_available,
        )
    finally:
        session.close()


def get_db(
    principal: Annotated[Principal, Depends(get_principal)],
) -> Iterator[TenantSession]:
    """Open a request-scoped session bound to the caller's organization."""
    session = SessionLocal()
    bind_session_to_organization(session, principal.organization_id)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def require_permission(permission: Permission):  # type: ignore[no-untyped-def]
    """Dependency factory enforcing a single permission server-side."""

    def dependency(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if not principal.has_permission(permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role {principal.role.value} lacks {permission.value}",
            )
        return principal

    return dependency


def require_location_access(principal: Principal, location_id: str) -> None:
    if not principal.can_access_location(location_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Location is outside your assignment"
        )
