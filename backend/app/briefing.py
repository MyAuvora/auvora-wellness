# ruff: noqa: E501
"""Daily briefing: what an owner or manager needs to know and do today."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from .assistant_memory import goal_progress
from .authorization import Permission
from .business_analytics import DATASETS, Row, load_rows
from .database import TenantSession
from .dependencies import Principal
from .models import CommunicationThread, Organization, Resource, ResourceStatus

ACTIVE_VISIT = {"draft", "held", "confirmed", "checked_in", "ready", "in_service"}
MEMBER_QUIET_DAYS = 21
LAPSED_REGULAR_VISITS = 3
LAPSED_DAYS = (30, 120)
EXPIRING_DAYS = 14
LIST_LIMIT = 8


def _can(principal: Principal, dataset: str) -> bool:
    return principal.has_permission(DATASETS[dataset].permission)


def _rows(
    db: TenantSession,
    principal: Principal,
    dataset: str,
    start: date | None = None,
    end: date | None = None,
) -> list[Row]:
    return load_rows(db, principal, dataset, start, end)[0]


def _local_time(value: datetime, tz: ZoneInfo) -> str:
    local = (
        value.astimezone(tz)
        if value.tzinfo
        else value.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    )
    return local.strftime("%I:%M %p").lstrip("0")


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _net_revenue(rows: list[Row]) -> float:
    return round(sum(float(row.get("net_revenue") or 0) for row in rows), 2)


def build_briefing(db: TenantSession, principal: Principal) -> dict[str, Any]:
    organization = db.get(Organization, principal.organization_id)
    tz = ZoneInfo(organization.timezone if organization else "UTC")
    today = datetime.now(tz).date()
    yesterday = today - timedelta(days=1)
    briefing: dict[str, Any] = {"date": today.strftime("%A, %B %-d, %Y")}
    actions: list[dict[str, Any]] = []

    def act(priority: int, title: str, why: str, ask: str) -> None:
        actions.append({"priority": priority, "title": title, "why": why, "ask": ask})

    goals = goal_progress(db, principal)
    if goals:
        briefing["goals"] = goals
        for goal in goals:
            if not goal["on_track"]:
                act(
                    1,
                    f"Catch up on the {goal['goal'].lower()} goal",
                    f"{goal['actual']:g} of {goal['target']:g} so far; "
                    f"{goal['expected_by_today']:g} expected by today.",
                    f"We're behind on the {goal['goal'].lower()} goal. What's driving it and "
                    "what can we do this week to catch up?",
                )

    if _can(principal, "appointments"):
        visits = _rows(db, principal, "appointments", yesterday, today + timedelta(days=1))
        todays = [row for row in visits if row["date"] == today.isoformat()]
        past = [row for row in visits if row["date"] == yesterday.isoformat()]
        tomorrow = [
            row
            for row in visits
            if row["date"] == (today + timedelta(days=1)).isoformat()
            and row["status"] in ACTIVE_VISIT
        ]
        booked = sorted(
            (row for row in todays if row["status"] in ACTIVE_VISIT | {"completed"}),
            key=lambda row: row["_at"],
        )
        briefing["today"] = {
            "sessions_booked": len(booked),
            "booked_minutes": sum(int(row.get("duration_minutes") or 0) for row in booked),
            "canceled": sum(row["status"] in {"canceled", "late_canceled"} for row in todays),
            "schedule": [
                {
                    "time": _local_time(row["_at"], tz),
                    "client": row.get("client_name", ""),
                    "service": row.get("service", ""),
                    "resource": row.get("resource", ""),
                    "status": row["status"],
                }
                for row in booked[:12]
            ],
            "more_sessions": max(0, len(booked) - 12),
        }
        briefing["tomorrow"] = {"sessions_booked": len(tomorrow)}
        briefing["yesterday"] = {
            "completed": sum(row["status"] == "completed" for row in past),
            "no_shows": sum(row["status"] == "no_show" for row in past),
            "cancellations": sum(row["status"] in {"canceled", "late_canceled"} for row in past),
        }
        if briefing["yesterday"]["no_shows"] >= 2:
            act(
                2,
                "Reduce no-shows",
                f"{briefing['yesterday']['no_shows']} no-shows yesterday.",
                "Who no-showed yesterday? Draft a friendly rebooking text to each of them.",
            )
        if len(booked) <= 2:
            act(
                2,
                "Fill today's open time",
                f"Only {len(booked)} session(s) booked today.",
                "Which services have open slots today? Suggest who to invite and draft the message.",
            )

    if principal.has_permission(Permission.REPORT_READ) and _can(principal, "invoices"):
        month_start = today.replace(day=1)
        last_month_end = month_start - timedelta(days=1)
        last_month_start = last_month_end.replace(day=1)
        same_day_last_month = min(last_month_start + timedelta(days=today.day - 1), last_month_end)
        this_month = _net_revenue(_rows(db, principal, "invoices", month_start, today))
        last_month = _net_revenue(
            _rows(db, principal, "invoices", last_month_start, same_day_last_month)
        )
        yesterday_revenue = _net_revenue(_rows(db, principal, "invoices", yesterday, yesterday))
        change = round((this_month - last_month) / last_month * 100, 1) if last_month else None
        sales = (
            _rows(db, principal, "sales", month_start, today) if _can(principal, "sales") else []
        )
        briefing["revenue"] = {
            "yesterday": _money(yesterday_revenue),
            "month_to_date": _money(this_month),
            "same_period_last_month": _money(last_month),
            "change_vs_last_month": f"{change:+.1f}%" if change is not None else "n/a",
            "memberships_sold_this_month": sum(
                row.get("item_type") == "membership" for row in sales
            ),
            "packages_sold_this_month": sum(row.get("item_type") == "package" for row in sales),
        }
        if change is not None and change < -10:
            act(
                1,
                "Revenue is behind last month",
                f"Month to date {_money(this_month)} vs {_money(last_month)} ({change:+.1f}%).",
                "Why is revenue down compared with last month, and what should I do this week to catch up?",
            )
        payments = (
            _rows(db, principal, "payments", today - timedelta(days=7), today)
            if _can(principal, "payments")
            else []
        )
        failed = [row for row in payments if row.get("status") == "failed"]
        briefing["revenue"]["failed_payments_last_7_days"] = len(failed)
        if failed:
            act(
                1,
                "Recover failed payments",
                f"{len(failed)} card payment(s) failed this week.",
                "List this week's failed payments and draft a message asking each client to update their card.",
            )

    if _can(principal, "leads"):
        leads = _rows(db, principal, "leads")
        open_leads = [
            row
            for row in leads
            if row.get("stage") not in {"won", "lost"} and not row.get("converted")
        ]
        overdue = [row for row in open_leads if row.get("follow_up_overdue")]
        untouched = [
            row
            for row in open_leads
            if row.get("stage") == "new" and row["_at"] and row["date"] < today.isoformat()
        ]
        week_ago = (today - timedelta(days=7)).isoformat()
        briefing["leads"] = {
            "new_last_7_days": sum(row["date"] >= week_ago for row in leads),
            "open": len(open_leads),
            "follow_ups_overdue": [row.get("lead_name", "") for row in overdue[:LIST_LIMIT]],
            "follow_ups_overdue_count": len(overdue),
            "new_not_contacted": len(untouched),
        }
        if overdue or untouched:
            act(
                1,
                "Follow up with leads",
                f"{len(overdue)} follow-up(s) overdue and {len(untouched)} new lead(s) not contacted.",
                "Which leads need follow-up today? Give me the list with a suggested message for each.",
            )

    if _can(principal, "clients"):
        clients = _rows(db, principal, "clients")
        quiet_members = sorted(
            (
                row
                for row in clients
                if row.get("has_active_membership")
                and (row.get("days_since_last_visit") or 0) >= MEMBER_QUIET_DAYS
            ),
            key=lambda row: -(row.get("days_since_last_visit") or 10_000),
        )
        never_visited = [
            row
            for row in clients
            if row.get("has_active_membership") and row.get("days_since_last_visit") is None
        ]
        lapsed = [
            row
            for row in clients
            if not row.get("has_active_membership")
            and (row.get("completed_visits") or 0) >= LAPSED_REGULAR_VISITS
            and row.get("days_since_last_visit") is not None
            and LAPSED_DAYS[0] <= row["days_since_last_visit"] <= LAPSED_DAYS[1]
        ]
        briefing["retention"] = {
            "members_not_seen_21_days": [
                {
                    "client": row.get("client_name", ""),
                    "days_since_last_visit": row.get("days_since_last_visit"),
                }
                for row in quiet_members[:LIST_LIMIT]
            ],
            "members_not_seen_21_days_count": len(quiet_members),
            "lapsed_regulars_count": len(lapsed),
            "members_never_visited": [
                row.get("client_name", "") for row in never_visited[:LIST_LIMIT]
            ],
        }
        if quiet_members:
            act(
                1,
                "Check in with quiet members",
                f"{len(quiet_members)} member(s) haven't visited in {MEMBER_QUIET_DAYS}+ days; they are the most likely to cancel.",
                f"Send a friendly check-in to members who haven't visited in {MEMBER_QUIET_DAYS}+ days, inviting them to book this week.",
            )
        if never_visited:
            act(
                1,
                "Get new members in the door",
                f"{len(never_visited)} member(s) are paying but have never visited.",
                "Send a welcome email to members who have never visited (days_since_last_visit is empty), inviting them to book their first session.",
            )
        if lapsed:
            act(
                2,
                "Win back former regulars",
                f"{len(lapsed)} past regular(s) without a membership stopped coming 30-120 days ago.",
                "Draft a win-back offer to past regulars who haven't visited in 30 to 120 days and send it after I confirm.",
            )

    if _can(principal, "memberships"):
        memberships = _rows(db, principal, "memberships")
        soon = (today + timedelta(days=EXPIRING_DAYS)).isoformat()
        past_due = [row for row in memberships if row.get("status") == "past_due"]
        ending = [
            row
            for row in memberships
            if row.get("status") == "active"
            and row.get("ends_on")
            and today.isoformat() <= row["ends_on"] <= soon
        ]
        briefing.setdefault("retention", {}).update(
            {
                "memberships_past_due": [
                    row.get("client_name", "") for row in past_due[:LIST_LIMIT]
                ],
                "memberships_ending_14_days": [
                    row.get("client_name", "") for row in ending[:LIST_LIMIT]
                ],
            }
        )
        if past_due:
            act(
                1,
                "Collect past-due memberships",
                f"{len(past_due)} membership(s) are past due.",
                "Show past-due memberships and draft a polite payment reminder for each.",
            )
        if ending:
            act(
                2,
                "Renew ending memberships",
                f"{len(ending)} membership(s) end in the next {EXPIRING_DAYS} days.",
                "Which memberships end in the next 14 days? Draft a renewal message for each.",
            )
    if _can(principal, "packages"):
        soon = (today + timedelta(days=EXPIRING_DAYS)).isoformat()
        expiring = [
            row
            for row in _rows(db, principal, "packages")
            if not row.get("expired") and row.get("expires_on") and row["expires_on"] <= soon
        ]
        briefing.setdefault("retention", {})["packages_expiring_14_days"] = [
            row.get("client_name", "") for row in expiring[:LIST_LIMIT]
        ]
        if expiring:
            act(
                2,
                "Use-it-or-lose-it reminders",
                f"{len(expiring)} package(s) expire within {EXPIRING_DAYS} days.",
                "Remind clients whose packages expire in the next 14 days to book their remaining sessions.",
            )

    if _can(principal, "tasks"):
        tasks = [
            row
            for row in _rows(db, principal, "tasks")
            if row.get("status") in {"open", "in_progress"}
        ]
        overdue_tasks = [row for row in tasks if row.get("overdue")]
        blocking = [row for row in tasks if row.get("blocks_booking")]
        briefing["operations"] = {
            "open_tasks": len(tasks),
            "overdue_tasks": [
                f"{row.get('title', '')} ({row.get('resource', '')})"
                for row in overdue_tasks[:LIST_LIMIT]
            ],
            "tasks_blocking_bookings": [
                f"{row.get('title', '')} ({row.get('resource', '')})"
                for row in blocking[:LIST_LIMIT]
            ],
        }
        if overdue_tasks or blocking:
            act(
                1,
                "Clear maintenance blockers",
                f"{len(overdue_tasks)} overdue task(s); {len(blocking)} blocking bookings.",
                "List overdue and booking-blocking maintenance tasks and tell me what to do about each.",
            )
    if principal.has_permission(Permission.RESOURCE_READ):
        statement = select(Resource.name, Resource.status).where(
            Resource.status != ResourceStatus.AVAILABLE
        )
        if not principal.all_locations:
            statement = statement.where(Resource.location_id.in_(principal.location_ids))
        briefing.setdefault("operations", {})["rooms_not_available"] = [
            f"{name} ({state.value.replace('_', ' ')})" for name, state in db.execute(statement)
        ]

    if _can(principal, "form_submissions"):
        review = [
            row
            for row in _rows(db, principal, "form_submissions")
            if row.get("status") in {"review_required", "warning"}
        ]
        briefing["forms_waiting_for_review"] = len(review)
        if review:
            act(
                2,
                "Review flagged forms",
                f"{len(review)} waiver/intake form(s) need staff review.",
                "Show forms waiting for review and what was flagged.",
            )
    if principal.has_permission(Permission.COMMUNICATION_READ):
        unread_query = select(func.count(CommunicationThread.id)).where(
            CommunicationThread.unread_count > 0, CommunicationThread.closed.is_(False)
        )
        if not principal.all_locations:
            unread_query = unread_query.where(
                CommunicationThread.location_id.in_(principal.location_ids)
            )
        unread = db.scalar(unread_query) or 0
        briefing["unread_conversations"] = unread
        if unread:
            act(
                2,
                "Reply to clients",
                f"{unread} client conversation(s) are unread.",
                "Summarize unread client messages and suggest replies.",
            )

    briefing["alerts"] = _alerts(db, principal, briefing, today)
    actions.sort(key=lambda item: item["priority"])
    briefing["recommended_actions"] = actions[:5]
    return briefing


def _alerts(
    db: TenantSession, principal: Principal, briefing: dict[str, Any], today: date
) -> list[dict[str, str]]:
    """Problems worth interrupting the owner for, most serious first."""
    alerts: list[dict[str, str]] = []

    def alert(level: str, title: str, detail: str, ask: str) -> None:
        alerts.append({"level": level, "title": title, "detail": detail, "ask": ask})

    if _can(principal, "appointments"):
        yesterday = today - timedelta(days=1)
        visits = _rows(db, principal, "appointments", today - timedelta(days=28), yesterday)
        split = (today - timedelta(days=14)).isoformat()
        recent = [row for row in visits if row["date"] >= split and row["status"] != "draft"]
        prior = [row for row in visits if row["date"] < split and row["status"] != "draft"]
        recent_no_shows = sum(row["status"] == "no_show" for row in recent)
        prior_no_shows = sum(row["status"] == "no_show" for row in prior)
        recent_rate = recent_no_shows / len(recent) if recent else 0.0
        prior_rate = prior_no_shows / len(prior) if prior else 0.0
        rising = 2 * recent_no_shows * len(prior) >= 3 * prior_no_shows * len(recent)
        if recent_no_shows >= 3 and 10 * recent_no_shows >= len(recent) and rising:
            alert(
                "high",
                "No-shows are rising",
                f"{recent_no_shows} no-shows in the last 14 days ({recent_rate:.0%} of visits), "
                f"up from {prior_rate:.0%} the 14 days before.",
                "Why are no-shows rising? Break the last 14 days down by service, weekday and client, and suggest fixes.",
            )
    revenue = briefing.get("revenue", {})
    change = revenue.get("change_vs_last_month", "n/a")
    if change != "n/a" and float(change.rstrip("%")) <= -15:
        alert(
            "high",
            "Revenue is behind last month",
            f"{revenue['month_to_date']} month to date, {change} vs the same days last month.",
            "Why is revenue behind last month? Use explain_change on invoices and tell me what to do this week.",
        )
    if revenue.get("failed_payments_last_7_days"):
        alert(
            "medium",
            "Payments are failing",
            f"{revenue['failed_payments_last_7_days']} failed payment(s) in the last 7 days.",
            "Which payments failed in the last 7 days? Draft a polite update-your-card message to each client.",
        )
    rooms = briefing.get("operations", {}).get("rooms_not_available", [])
    if rooms:
        alert(
            "high",
            "Room out of service" if len(rooms) == 1 else f"{len(rooms)} rooms out of service",
            f"Cannot be booked: {', '.join(rooms)}.",
            "Which rooms are out of service right now, what is keeping each one out "
            "(open tasks), and which upcoming bookings are affected?",
        )
    if _can(principal, "clients") and principal.has_permission(Permission.REPORT_READ):
        clients = [row for row in _rows(db, principal, "clients") if row.get("lifetime_spend")]
        clients.sort(key=lambda row: -float(row["lifetime_spend"]))
        top = clients[: max(5, len(clients) // 10)]
        quiet = [row for row in top if 21 <= (row.get("days_since_last_visit") or 0) <= 90]
        if quiet:
            names = ", ".join(row["client_name"] for row in quiet[:3])
            # Names stay out of `ask`: it is sent as the owner's own words.
            alert(
                "medium",
                "Top clients going quiet",
                f"{len(quiet)} of your highest-spending clients have not visited in 3+ weeks ({names}).",
                "Which of our top-spending clients have not visited in 3 to 13 weeks? Show "
                "their visit history and draft a personal check-in from me for each.",
            )
    order = {"high": 0, "medium": 1}
    alerts.sort(key=lambda item: order.get(item["level"], 2))
    return alerts[:6]
