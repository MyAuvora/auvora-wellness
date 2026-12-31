"""Email each owner and manager their Ask Auvora briefing once each morning."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select

from .briefing import build_briefing
from .config import Settings
from .database import TenantSession
from .dependencies import Principal
from .models import (
    Organization,
    OrganizationMembership,
    OrganizationRole,
    StaffProfile,
    UserAccount,
)

logger = logging.getLogger(__name__)
BRIEFING_ROLES = (OrganizationRole.OWNER, OrganizationRole.MANAGER)
_sent_keys: set[str] = set()


def briefing_text(briefing: dict[str, Any], studio: str) -> str:
    lines = [f"Good morning! Here is {studio} for {briefing['date']}.", ""]
    for alert in briefing.get("alerts", []):
        lines.append(f"ALERT: {alert['title']} - {alert['detail']}")
    today = briefing.get("today")
    if today:
        lines.append(f"Today: {today['sessions_booked']} sessions booked.")
    revenue = briefing.get("revenue")
    if revenue:
        lines.append(
            f"Revenue this month: {revenue['month_to_date']} "
            f"({revenue['change_vs_last_month']} vs last month)."
        )
    for goal in briefing.get("goals", []):
        pace = "on pace" if goal["on_track"] else "behind pace"
        lines.append(f"Goal - {goal['goal']}: {goal['actual']:g} of {goal['target']:g} ({pace}).")
    actions = briefing.get("recommended_actions", [])
    if actions:
        lines += ["", "Top things to do today:"]
        lines += [f"{i}. {item['title']} - {item['why']}" for i, item in enumerate(actions, 1)]
    lines += ["", "Open Ask Auvora at https://wellness.myauvora.com to handle any of these."]
    return "\n".join(lines)


def send_daily_briefings(
    session: TenantSession,
    organization: Organization,
    settings: Settings,
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> int:
    if not (settings.resend_api_key and settings.communications_email_from):
        return 0
    local_now = (now or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo(organization.timezone))
    if local_now.hour < settings.briefing_delivery_hour:
        return 0
    http = client or httpx.Client(timeout=10.0)
    sent = 0
    memberships = session.scalars(
        select(OrganizationMembership).where(
            OrganizationMembership.active.is_(True),
            OrganizationMembership.role.in_(BRIEFING_ROLES),
        )
    ).all()
    for membership in memberships:
        key = f"briefing-{organization.id}-{membership.user_id}-{local_now.date()}"
        if key in _sent_keys:
            continue
        user = session.get(UserAccount, membership.user_id)
        if user is None or not user.email:
            continue
        locations = tuple(
            session.scalars(
                select(StaffProfile.location_id).where(
                    StaffProfile.user_id == membership.user_id, StaffProfile.active.is_(True)
                )
            )
        )
        principal = Principal(
            organization_id=organization.id,
            organization_slug=organization.slug,
            user_id=membership.user_id,
            clerk_user_id=f"system:briefing:{membership.user_id}",
            role=membership.role,
            location_ids=locations,
            all_locations=membership.role is OrganizationRole.OWNER,
            development=False,
        )
        briefing = build_briefing(session, principal)
        try:
            response = http.post(
                f"{settings.resend_api_base.rstrip('/')}/emails",
                headers={
                    "Authorization": f"Bearer {settings.resend_api_key}",
                    "Idempotency-Key": key,
                },
                json={
                    "from": settings.communications_email_from,
                    "to": [user.email],
                    "subject": f"Your {organization.name} briefing for {briefing['date']}",
                    "text": briefing_text(briefing, organization.name),
                },
            )
            response.raise_for_status()
            _sent_keys.add(key)
            sent += 1
        except httpx.HTTPError:
            logger.exception("Briefing email failed for organization %s", organization.id)
    return sent
