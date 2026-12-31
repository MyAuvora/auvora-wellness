"""Goals and remembered notes that give Ask Auvora context between chats."""

from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .authorization import Permission
from .business_analytics import DATASETS, load_rows
from .database import TenantSession
from .dependencies import Principal
from .models import AssistantMemory, Organization

GoalMetric = Literal["revenue", "completed_visits", "new_members", "new_leads", "new_clients"]
GOAL_LABELS = {
    "revenue": "Net revenue",
    "completed_visits": "Completed visits",
    "new_members": "New memberships",
    "new_leads": "New leads",
    "new_clients": "New clients",
}
GOAL_SOURCES = {
    "revenue": "invoices",
    "completed_visits": "appointments",
    "new_members": "memberships",
    "new_leads": "leads",
    "new_clients": "clients",
}
NOTE_LIMIT = 30


class GoalSet(BaseModel):
    metric: GoalMetric
    target: float = Field(gt=0, description="Revenue in dollars, or a count")
    month: str | None = Field(
        default=None,
        pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
        description="YYYY-MM; defaults to this month",
    )


class NoteCreate(BaseModel):
    note: str = Field(
        min_length=3,
        max_length=500,
        description="A preference, fact or standing instruction worth remembering",
    )


class MemoryDelete(BaseModel):
    memory_id: str = Field(min_length=1, max_length=64)


def _today(db: TenantSession, principal: Principal) -> date:
    organization = db.get(Organization, principal.organization_id)
    return datetime.now(ZoneInfo(organization.timezone if organization else "UTC")).date()


def _user_key(principal: Principal) -> str:
    return principal.user_id or principal.clerk_user_id


def _actual(db: TenantSession, principal: Principal, metric: str, start: date, end: date) -> float:
    dataset = GOAL_SOURCES[metric]
    if not principal.has_permission(DATASETS[dataset].permission):
        return 0.0
    rows = load_rows(db, principal, dataset, start, end)[0]
    if metric == "revenue":
        return round(sum(float(row.get("net_revenue") or 0) for row in rows), 2)
    if metric == "completed_visits":
        return float(sum(row.get("status") == "completed" for row in rows))
    return float(len(rows))


def goal_progress(db: TenantSession, principal: Principal) -> list[dict[str, Any]]:
    today = _today(db, principal)
    period = today.strftime("%Y-%m")
    goals = db.scalars(
        select(AssistantMemory).where(
            AssistantMemory.kind == "goal", AssistantMemory.period == period
        )
    ).all()
    if not goals or not principal.has_permission(Permission.REPORT_READ):
        return []
    start = today.replace(day=1)
    days = monthrange(today.year, today.month)[1]
    progress = []
    for goal in sorted(goals, key=lambda item: item.metric or ""):
        target = float(goal.target or 0)
        actual = _actual(db, principal, goal.metric or "", start, today)
        expected = target * today.day / days
        progress.append(
            {
                "goal_id": goal.id,
                "goal": GOAL_LABELS.get(goal.metric or "", goal.metric),
                "month": period,
                "target": target,
                "actual": actual,
                "percent_of_target": f"{actual / target:.0%}" if target else "n/a",
                "expected_by_today": round(expected, 2),
                "on_track": actual >= expected,
                "needed_per_remaining_day": round(
                    max(0.0, target - actual) / max(1, days - today.day + 1), 2
                ),
            }
        )
    return progress


def set_goal(db: TenantSession, principal: Principal, args: GoalSet) -> object:
    period = args.month or _today(db, principal).strftime("%Y-%m")
    try:
        with db.begin_nested():
            goal = _save_goal(db, principal, args, period)
    except IntegrityError:
        goal = _save_goal(db, principal, args, period)
    return {"goal_id": goal.id, "metric": args.metric, "month": period, "target": args.target}


def _save_goal(
    db: TenantSession, principal: Principal, args: GoalSet, period: str
) -> AssistantMemory:
    goal = db.scalar(
        select(AssistantMemory).where(
            AssistantMemory.kind == "goal",
            AssistantMemory.metric == args.metric,
            AssistantMemory.period == period,
        )
    )
    if goal is None:
        goal = AssistantMemory(
            organization_id=principal.organization_id,
            kind="goal",
            metric=args.metric,
            period=period,
            user_id=_user_key(principal),
        )
        db.add(goal)
    goal.target = args.target
    db.flush()
    return goal


def remember(db: TenantSession, principal: Principal, args: NoteCreate) -> object:
    notes = _notes(db, principal)
    if len(notes) >= NOTE_LIMIT:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Already remembering {NOTE_LIMIT} notes; forget one first",
        )
    note = AssistantMemory(
        organization_id=principal.organization_id,
        kind="note",
        user_id=_user_key(principal),
        text=args.note.strip(),
    )
    db.add(note)
    db.flush()
    return {"memory_id": note.id, "note": note.text}


def forget(db: TenantSession, principal: Principal, args: MemoryDelete) -> object:
    memory = db.get(AssistantMemory, args.memory_id)
    own_note = (
        memory is not None and memory.kind == "note" and memory.user_id == _user_key(principal)
    )
    goal = (
        memory is not None
        and memory.kind == "goal"
        and principal.has_permission(Permission.REPORT_READ)
    )
    if memory is None or not (own_note or goal):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Memory not found")
    db.delete(memory)
    db.flush()
    return {"forgotten": args.memory_id}


def _notes(db: TenantSession, principal: Principal) -> list[AssistantMemory]:
    return list(
        db.scalars(
            select(AssistantMemory)
            .where(AssistantMemory.kind == "note", AssistantMemory.user_id == _user_key(principal))
            .order_by(AssistantMemory.created_at)
        )
    )


def list_memory(db: TenantSession, principal: Principal, _args: object = None) -> object:
    return {
        "goals_this_month": goal_progress(db, principal),
        "notes": [{"memory_id": note.id, "note": note.text} for note in _notes(db, principal)],
    }


def memory_context(db: TenantSession, principal: Principal) -> str:
    notes = _notes(db, principal)
    goals = goal_progress(db, principal)
    parts = []
    if notes:
        parts.append(
            "Things this user asked you to remember (follow them): "
            + " | ".join(f"[{note.id}] {note.text}" for note in notes)
            + "."
        )
    if goals:
        parts.append(
            "This month's goals: "
            + "; ".join(
                f"{goal['goal']} {goal['actual']:g} of {goal['target']:g} "
                f"({goal['percent_of_target']}, {'on' if goal['on_track'] else 'behind'} pace)"
                for goal in goals
            )
            + ". Relate answers to these goals when relevant."
        )
    return " ".join(parts)
