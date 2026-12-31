from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.assistant import ChatMessage
from app.database import TenantSession
from app.main import app
from tests.test_assistant import (
    FakeAssistantClient,
    ask,
    development_headers,
    fake_client,  # noqa: F401
    tool_call,
)


def add_leads(client: TestClient) -> None:
    for name, zip_code, source in [
        ("Ava", "32789", "website"),
        ("Ben", "32789", "social"),
        ("Cy", "32789", "website"),
        ("Dee", "32801", "referral"),
        ("Eli", "", "walk_in"),
    ]:
        response = client.post(
            "/api/v1/leads",
            headers=development_headers(),
            json={"first_name": name, "postal_code": zip_code, "source": source},
        )
        assert response.status_code == 201, response.text
        assert response.json()["postal_code"] == zip_code


def tool_result(fake: FakeAssistantClient) -> Any:
    return json.loads(fake.requests[1][-1]["content"])


def test_owner_can_rank_lead_zip_codes(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    fake_client.replies = [
        tool_call(
            "query_business_data",
            {"dataset": "leads", "group_by": ["postal_code"], "metrics": ["count"]},
        ),
        ChatMessage(content="32789 leads."),
    ]
    with TestClient(app) as client:
        add_leads(client)
        response = ask(client, "Which zip codes are we getting the most leads from?")

    assert response.status_code == 200
    result = tool_result(fake_client)["result"]
    assert result["matched_records"] == 5
    assert result["rows"][0] == {"postal_code": "32789", "count": 3, "percent_of_records": 60.0}
    assert {"postal_code": "(not recorded)", "count": 1, "percent_of_records": 20.0} in result[
        "rows"
    ]
    assert "missing_data" in result
    assert "query_business_data" in fake_client.requests[0][0]["content"]


def test_filters_and_time_groups(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    fake_client.replies = [
        tool_call(
            "query_business_data",
            {
                "dataset": "leads",
                "filters": [
                    {"field": "source", "op": "in", "value": ["website", "social"]},
                    {"field": "year", "op": "eq", "value": datetime.now(timezone.utc).year},
                ],
                "group_by": ["month", "source"],
                "metrics": ["count", "count_distinct:postal_code", "percent_true:converted"],
            },
        ),
        ChatMessage(content="Done."),
    ]
    with TestClient(app) as client:
        add_leads(client)
        ask(client, "Website vs social leads by month")

    rows = tool_result(fake_client)["result"]["rows"]
    assert sum(row["count"] for row in rows) == 3
    assert {row["source"] for row in rows} == {"website", "social"}
    assert all(len(row["month"]) == 7 for row in rows)
    assert all(row["percent_true:converted"] == 0.0 for row in rows)


def test_unknown_fields_are_explained(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    fake_client.replies = [
        tool_call("query_business_data", {"dataset": "leads", "group_by": ["favorite_color"]}),
        ChatMessage(content="Not tracked."),
    ]
    with TestClient(app) as client:
        ask(client, "Leads by favorite color")

    error = tool_result(fake_client)["error"]
    assert "favorite_color" in error and "postal_code" in error


def test_analytics_is_for_owners_and_managers_only(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    fake_client.replies = [
        tool_call("query_business_data", {"dataset": "invoices", "metrics": ["sum:paid"]}),
        ChatMessage(content="No."),
    ]
    with TestClient(app) as client:
        ask(client, "Revenue?", role="front_desk")

    assert "query_business_data" not in fake_client.tool_names[0]
    assert "Role lacks report:read" in tool_result(fake_client)["error"]


def test_client_stats_cover_only_this_studio(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    fake_client.replies = [
        tool_call(
            "query_business_data",
            {"dataset": "clients", "group_by": ["client_name"], "metrics": ["sum:lifetime_spend"]},
        ),
        ChatMessage(content="Done."),
    ]
    with TestClient(app) as client:
        updated = client.patch(
            "/api/v1/clients/client_a",
            headers=development_headers(),
            json={"postal_code": "32789", "city": "Winter Park"},
        )
        ask(client, "Top clients by spend")

    assert updated.json()["postal_code"] == "32789"
    names = {row["client_name"] for row in tool_result(fake_client)["result"]["rows"]}
    assert "Maya Brooks" in names
    assert "Jordan Lee" not in names


def test_totals_without_grouping_explain_how_to_rank(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    fake_client.replies = [
        tool_call(
            "query_business_data",
            {
                "dataset": "clients",
                "metrics": ["sum:lifetime_spend"],
                "sort_by": "sum:lifetime_spend",
            },
        ),
        ChatMessage(content="Done."),
    ]
    with TestClient(app) as client:
        ask(client, "Top clients by spend")

    result = tool_result(fake_client)["result"]
    assert result["groups"] == 1
    assert "add group_by" in result["hint"]
