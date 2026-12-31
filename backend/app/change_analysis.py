# ruff: noqa: E501
"""Explain why a business number changed between two periods."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from fastapi import HTTPException, status
from pydantic import BaseModel, Field

from .business_analytics import (
    DATASETS,
    NOT_RECORDED,
    AnalyticsFilter,
    Row,
    _matches,
    _number,
    load_rows,
)
from .database import TenantSession
from .dependencies import Principal

DEFAULT_BREAKDOWNS = {
    "invoices": ["items", "location", "client_name"],
    "sales": ["item", "item_type", "location"],
    "appointments": ["service", "status", "location", "weekday"],
    "leads": ["source", "interest", "postal_code"],
    "payments": ["status", "location"],
    "memberships": ["plan", "status"],
    "clients": ["home_location", "status"],
}


class ChangeQuery(BaseModel):
    dataset: str = Field(description="Any query_business_data dataset")
    metric: str = Field(
        default="count", description="count or sum:<numeric field>, e.g. sum:net_revenue"
    )
    start_date: date
    end_date: date
    compare_start_date: date | None = Field(
        default=None, description="Defaults to the equal-length period just before"
    )
    compare_end_date: date | None = None
    filters: list[AnalyticsFilter] = Field(default_factory=list, max_length=10)
    breakdowns: list[str] = Field(
        default_factory=list, max_length=4, description="Fields to attribute the change to"
    )


def _value(rows: list[Row], metric: str) -> float:
    if metric == "count":
        return float(len(rows))
    field = metric.split(":", 1)[1]
    return round(sum(_number(row.get(field)) or 0.0 for row in rows), 2)


def explain_change(db: TenantSession, principal: Principal, args: ChangeQuery) -> object:
    dataset = DATASETS.get(args.dataset)
    if dataset is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"Unknown dataset; use one of {sorted(DATASETS)}"
        )
    if args.metric != "count" and not (
        args.metric.startswith("sum:") and args.metric[4:] in dataset.numeric
    ):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"metric must be count or sum:<field> with field in {sorted(dataset.numeric)}",
        )
    if args.start_date > args.end_date:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "start_date is after end_date")
    length = (args.end_date - args.start_date).days + 1
    compare_end = args.compare_end_date or args.start_date - timedelta(days=1)
    compare_start = args.compare_start_date or compare_end - timedelta(days=length - 1)
    fields = set(dataset.fields) | {"weekday", "hour", "week", "month"}
    breakdowns = args.breakdowns or [
        name for name in DEFAULT_BREAKDOWNS.get(args.dataset, []) if name in fields
    ]
    unknown = [
        name for name in [*breakdowns, *(item.field for item in args.filters)] if name not in fields
    ]
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Unknown field(s) {unknown}; available: {sorted(fields)}",
        )

    def period(start: date, end: date) -> list[Row]:
        rows = load_rows(db, principal, args.dataset, start, end)[0]
        return [row for row in rows if all(_matches(row, item) for item in args.filters)]

    current, previous = period(args.start_date, args.end_date), period(compare_start, compare_end)
    now, before = _value(current, args.metric), _value(previous, args.metric)
    drivers = {}
    for name in breakdowns:
        groups: dict[str, list[list[Row]]] = defaultdict(lambda: [[], []])
        for index, rows in enumerate((current, previous)):
            for row in rows:
                key = str(row.get(name)) if row.get(name) not in (None, "") else NOT_RECORDED
                groups[key][index].append(row)
        changes = [
            {
                "value": key,
                "current": _value(cur, args.metric),
                "previous": _value(prev, args.metric),
                "change": round(_value(cur, args.metric) - _value(prev, args.metric), 2),
            }
            for key, (cur, prev) in groups.items()
        ]
        changes.sort(key=lambda item: -abs(float(str(item["change"]))))
        drivers[name] = changes[:6]
    return {
        "metric": args.metric,
        "current_period": {
            "start": args.start_date.isoformat(),
            "end": args.end_date.isoformat(),
            "value": now,
            "records": len(current),
        },
        "comparison_period": {
            "start": compare_start.isoformat(),
            "end": compare_end.isoformat(),
            "value": before,
            "records": len(previous),
        },
        "change": round(now - before, 2),
        "change_percent": f"{(now - before) / before * 100:+.1f}%" if before else "n/a",
        "biggest_drivers_by": drivers,
    }
