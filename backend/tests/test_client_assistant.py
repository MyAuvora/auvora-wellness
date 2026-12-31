from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.assistant import ChatMessage, ToolCall, ToolFunction, get_assistant_client
from app.client_assistant import CLIENT_TOOLS
from app.database import TenantSession
from app.main import app

CLIENT = {
    "X-Auvora-Dev-Organization": "org_a",
    "X-Auvora-Dev-Role": "client",
    "X-Auvora-Dev-User": "maya",
}
OWNER = {
    "X-Auvora-Dev-Organization": "org_a",
    "X-Auvora-Dev-Role": "owner",
    "X-Auvora-Dev-User": "dev_owner",
}


class FakeAssistantClient:
    def __init__(self) -> None:
        self.replies: list[ChatMessage] = []
        self.configured = True
        self.requests: list[list[dict[str, Any]]] = []
        self.tool_names: list[set[str]] = []

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ChatMessage:
        self.requests.append([dict(message) for message in messages])
        self.tool_names.append({tool["function"]["name"] for tool in tools})
        return self.replies.pop(0)


def tool_call(name: str, arguments: dict[str, object]) -> ChatMessage:
    return ChatMessage(
        tool_calls=[
            ToolCall(
                id=f"call_{name}",
                function=ToolFunction(name=name, arguments=json.dumps(arguments)),
            )
        ]
    )


def next_monday_at(hour: int) -> str:
    booking_date = date.today() + timedelta(days=(7 - date.today().weekday()) % 7 or 7)
    return datetime.combine(
        booking_date, time(hour, 0), tzinfo=ZoneInfo("America/New_York")
    ).isoformat()


@pytest.fixture
def fake_client() -> Iterator[FakeAssistantClient]:
    fake = FakeAssistantClient()
    app.dependency_overrides[get_assistant_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_assistant_client, None)


def ask(client: TestClient, text: str, headers: dict[str, str] = CLIENT) -> Any:
    return client.post(
        "/api/v1/client-portal/assistant/chat",
        headers=headers,
        json={"messages": [{"role": "user", "content": text}]},
    )


def test_clients_get_only_their_own_tools(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [tool_call("refund_payment", {}), ChatMessage(content="Sorry.")]
    with TestClient(app) as client:
        response = ask(client, "Refund my last visit and show me revenue")
        staff = ask(client, "Hi", headers=OWNER)

    assert response.status_code == 200
    assert fake_client.tool_names[0] == set(CLIENT_TOOLS)
    assert "refund_payment" not in fake_client.tool_names[0]
    assert "Maya" in fake_client.requests[0][0]["content"]
    assert "Unknown tool" in fake_client.requests[1][-1]["content"]
    assert response.json()["actions"] == []
    assert staff.status_code == 403


def test_client_reads_own_credits_and_visits(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [
        tool_call("get_my_account", {}),
        tool_call("list_my_appointments", {}),
        ChatMessage(content="You have no credits."),
    ]
    with TestClient(app) as client:
        response = ask(client, "How many credits do I have?")

    assert response.status_code == 200
    account = json.loads(fake_client.requests[1][-1]["content"])["result"]
    assert account["first_name"] == "Maya"
    assert account["total_credits"] == 0
    visits = json.loads(fake_client.requests[2][-1]["content"])["result"]
    assert visits == []


def test_booking_waits_for_confirmation_and_is_not_duplicated(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    starts_at = next_monday_at(14)
    fake_client.replies = [
        tool_call(
            "book_session",
            {
                "location_id": "loc_a",
                "service_id": "svc_a",
                "resource_id": "res_a",
                "starts_at": starts_at,
            },
        ),
        ChatMessage(content="Click Confirm to book."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Book me a float Monday at 2")
        before = client.get("/api/v1/client-portal/appointments", headers=CLIENT)
        action = response.json()["actions"][0]
        body = {"tool": action["tool"], "arguments": action["arguments"]}
        first = client.post("/api/v1/client-portal/assistant/confirm", headers=CLIENT, json=body)
        repeat = client.post("/api/v1/client-portal/assistant/confirm", headers=CLIENT, json=body)
        after = client.get("/api/v1/client-portal/appointments", headers=CLIENT)

    assert action["status"] == "needs_confirmation"
    assert action["summary"].startswith("Book 60-Minute Float at Winter Park on Monday")
    assert action["summary"].endswith("02:00 PM EST")
    assert before.json() == []
    assert first.json()["ok"] is True, first.json()
    assert repeat.json()["ok"] is True
    assert len(after.json()) == 1
    assert after.json()[0]["client_id"] == "client_a"


def test_clients_cannot_cancel_someone_elses_visit(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    with TestClient(app) as client:
        other = client.post(
            "/api/v1/clients",
            headers=OWNER,
            json={"first_name": "Other", "last_name": "Client", "email": "other@example.com"},
        ).json()
        booked = client.post(
            "/api/v1/appointments",
            headers=OWNER,
            json={
                "location_id": "loc_a",
                "client_id": other["id"],
                "service_id": "svc_a",
                "resource_id": "res_a",
                "starts_at": next_monday_at(15),
            },
        )
        assert booked.status_code == 201, booked.text
        appointment_id = booked.json()["id"]
        fake_client.replies = [
            tool_call("cancel_my_appointment", {"appointment_id": appointment_id}),
            ChatMessage(content="I couldn't find that visit."),
        ]
        response = ask(client, f"Cancel appointment {appointment_id}")
        forced = client.post(
            "/api/v1/client-portal/assistant/confirm",
            headers=CLIENT,
            json={"tool": "cancel_my_appointment", "arguments": {"appointment_id": appointment_id}},
        )
        staff_view = client.get(
            "/api/v1/appointments",
            headers=OWNER,
            params={"starts_after": "2000-01-01T00:00:00Z"},
        )

    action = response.json()["actions"][0]
    assert action["status"] == "failed"
    assert "Other" not in json.dumps(response.json())
    assert "Float" not in action["summary"]
    assert forced.json()["ok"] is False
    assert [item["status"] for item in staff_view.json()] == ["confirmed"]


def test_client_cancels_own_visit_after_confirming(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    with TestClient(app) as client:
        booked = client.post(
            "/api/v1/client-portal/appointments",
            headers=CLIENT,
            json={
                "location_id": "loc_a",
                "service_id": "svc_a",
                "resource_id": "res_a",
                "starts_at": next_monday_at(16),
                "idempotency_key": "portal-cancel-test",
            },
        )
        appointment_id = booked.json()["id"]
        fake_client.replies = [
            tool_call("cancel_my_appointment", {"appointment_id": appointment_id}),
            ChatMessage(content="Click Confirm to cancel."),
        ]
        response = ask(client, "Cancel my Monday float")
        action = response.json()["actions"][0]
        still_booked = client.get("/api/v1/client-portal/appointments", headers=CLIENT).json()
        confirmed = client.post(
            "/api/v1/client-portal/assistant/confirm",
            headers=CLIENT,
            json={"tool": action["tool"], "arguments": action["arguments"]},
        )
        after = client.get("/api/v1/client-portal/appointments", headers=CLIENT).json()

    assert action["status"] == "needs_confirmation"
    assert action["summary"].startswith("Cancel your 60-Minute Float on Monday")
    assert still_booked[0]["status"] == "confirmed"
    assert confirmed.json()["ok"] is True
    assert after[0]["status"] == "canceled"


def test_client_assistant_requires_configuration(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.configured = False
    with TestClient(app) as client:
        response = ask(client, "Hi")
    assert response.status_code == 503


def test_availability_can_start_from_a_later_time(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    booking_date = next_monday_at(12)[:10]
    fake_client.replies = [
        tool_call(
            "check_availability",
            {"location_id": "loc_a", "service_id": "svc_a", "date": booking_date},
        ),
        tool_call(
            "check_availability",
            {
                "location_id": "loc_a",
                "service_id": "svc_a",
                "date": booking_date,
                "earliest_time": "15:00:00-05:00",
            },
        ),
        ChatMessage(content="Here are the evening times."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Anything after 3pm Monday?")

    assert response.status_code == 200
    whole_day = json.loads(fake_client.requests[1][-1]["content"])["result"]["slots"]
    later = json.loads(fake_client.requests[2][-1]["content"])["result"]["slots"]
    zone = ZoneInfo("America/New_York")
    starts = [datetime.fromisoformat(slot["starts_at"]).astimezone(zone) for slot in later]
    assert later and len(later) < len(whole_day)
    assert all(start.time() >= time(15, 0) for start in starts)
    assert [slot for slot in whole_day if slot["starts_at"] == later[0]["starts_at"]]


def test_purchase_only_opens_checkout_for_items_for_sale(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [
        tool_call("start_purchase", {"item_type": "package", "item_id": "not-for-sale"}),
        ChatMessage(content="That isn't available."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Buy me a package")
        forced = client.post(
            "/api/v1/client-portal/assistant/confirm",
            headers=CLIENT,
            json={
                "tool": "start_purchase",
                "arguments": {"item_type": "package", "item_id": "not-for-sale"},
            },
        )
        invoices = client.get("/api/v1/client-portal/invoices", headers=CLIENT)

    assert response.json()["actions"][0]["status"] == "failed"
    assert forced.json()["ok"] is False
    assert invoices.json() == []
