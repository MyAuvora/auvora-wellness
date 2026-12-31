from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.assistant import ChatMessage, ToolCall, ToolFunction, get_assistant_client
from app.database import TenantSession
from app.main import app


def development_headers(role: str = "owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": "org_a",
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


class FakeAssistantClient:
    def __init__(self, replies: list[ChatMessage], configured: bool = True) -> None:
        self.replies = replies
        self.configured = configured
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


@pytest.fixture
def fake_client() -> Iterator[FakeAssistantClient]:
    fake = FakeAssistantClient([])
    app.dependency_overrides[get_assistant_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_assistant_client, None)


def ask(client: TestClient, text: str, role: str = "owner") -> Any:
    return client.post(
        "/api/v1/assistant/chat",
        headers=development_headers(role),
        json={"messages": [{"role": "user", "content": text}]},
    )


def test_assistant_takes_actions_and_reports_them(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [
        tool_call(
            "create_client",
            {"first_name": "Avery", "last_name": "Stone", "email": "avery@example.com"},
        ),
        ChatMessage(content="Added Avery Stone."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Add Avery Stone, avery@example.com")
        clients = client.get(
            "/api/v1/clients", params={"query": "Avery"}, headers=development_headers()
        )

    assert response.status_code == 200
    assert response.json() == {
        "reply": "Added Avery Stone.",
        "actions": [
            {
                "tool": "create_client",
                "summary": "Created client Avery Stone (email avery@example.com)",
                "ok": True,
                "status": "done",
                "arguments": None,
            }
        ],
    }
    assert [item["email"] for item in clients.json()] == ["avery@example.com"]
    tool_message = fake_client.requests[1][-1]
    assert tool_message["role"] == "tool"
    assert "avery@example.com" in tool_message["content"]


def test_assistant_reports_failed_actions_without_applying_them(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    fake_client.replies = [
        tool_call(
            "book_appointment",
            {
                "location_id": "loc_a",
                "client_id": "client_a",
                "service_id": "svc_a",
                "resource_id": "res_a",
                "starts_at": past,
            },
        ),
        ChatMessage(content="That time has already passed."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Book client A two hours ago")
        appointments = client.get(
            "/api/v1/appointments",
            params={"starts_after": "2000-01-01T00:00:00Z"},
            headers=development_headers(),
        )

    assert response.status_code == 200
    assert response.json()["actions"] == [
        {
            "tool": "book_appointment",
            "summary": "Appointment start time must be in the future",
            "ok": False,
            "status": "failed",
            "arguments": None,
        }
    ]
    assert appointments.json() == []


def test_assistant_reads_live_studio_data(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [tool_call("get_dashboard", {}), ChatMessage(content="All clear.")]
    with TestClient(app) as client:
        response = ask(client, "How is the studio doing?")

    assert response.status_code == 200
    assert response.json()["actions"] == []
    system_prompt = fake_client.requests[0][0]["content"]
    assert "Ask Auvora" in system_prompt
    assert "metrics" in fake_client.requests[1][-1]["content"]


def test_front_desk_assistant_gets_front_desk_tools_only(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [
        tool_call("refund_payment", {"payment_id": "pay_x", "amount_cents": 100, "reason": "x"}),
        ChatMessage(content="A manager has to do that."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Refund the last payment", role="front_desk")

    assert response.status_code == 200
    offered = fake_client.tool_names[0]
    assert {"list_appointments", "book_appointment", "get_client_account", "create_lead"} <= offered
    assert not offered & {
        "get_insights",
        "get_dashboard",
        "refund_payment",
        "adjust_credits",
        "invite_staff",
        "update_service",
        "update_studio_details",
    }
    assert "front desk staff" in fake_client.requests[0][0]["content"]
    assert "Role lacks payment:refund" in fake_client.requests[1][-1]["content"]
    assert response.json()["actions"][0]["ok"] is False


def test_manager_assistant_excludes_owner_only_tools(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [ChatMessage(content="Hi")]
    with TestClient(app) as client:
        response = ask(client, "Hello", role="manager")
        owner = client.get("/api/v1/assistant/capabilities", headers=development_headers())

    assert response.status_code == 200
    offered = fake_client.tool_names[0]
    assert {"get_insights", "refund_payment", "adjust_credits", "invite_staff"} <= offered
    assert "update_studio_details" not in offered
    assert "update_studio_details" in owner.json()["tools"]


def test_clients_cannot_use_the_staff_assistant(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    with TestClient(app) as client:
        response = ask(client, "Show revenue", role="client")

    assert response.status_code == 403
    assert fake_client.requests == []


def test_sensitive_actions_wait_for_confirmation(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [
        tool_call(
            "adjust_credits",
            {"client_id": "client_a", "amount": 3, "reason": "Goodwill for late start"},
        ),
        ChatMessage(content="Click Confirm to add 3 credits."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Give client A 3 credits for the late start")
        before = client.get("/api/v1/clients/client_a/commerce", headers=development_headers())
        action = response.json()["actions"][0]
        confirm = {"tool": action["tool"], "arguments": action["arguments"]}
        first = client.post(
            "/api/v1/assistant/confirm", headers=development_headers(), json=confirm
        )
        repeat = client.post(
            "/api/v1/assistant/confirm", headers=development_headers(), json=confirm
        )
        after = client.get("/api/v1/clients/client_a/commerce", headers=development_headers())
        denied = client.post(
            "/api/v1/assistant/confirm", headers=development_headers("front_desk"), json=confirm
        )

    assert action["status"] == "needs_confirmation"
    assert action["summary"] == "Add 3 credits: Goodwill for late start"
    assert action["arguments"]["confirmation_id"]
    assert before.json()["balances"] == []
    assert "Confirm" in fake_client.requests[1][-1]["content"]
    assert first.status_code == 200
    assert first.json()["ok"] is True
    assert repeat.json()["ok"] is False, repeat.json()
    assert sum(item["amount"] for item in after.json()["credit_entries"]) == 3
    assert denied.status_code == 403


def test_cancellations_need_confirmation_but_check_ins_do_not(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [
        tool_call(
            "update_appointment_status", {"appointment_id": "appt_missing", "status": "canceled"}
        ),
        tool_call(
            "update_appointment_status", {"appointment_id": "appt_missing", "status": "checked_in"}
        ),
        ChatMessage(content="Done."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Cancel then check in", role="front_desk")

    statuses = [action["status"] for action in response.json()["actions"]]
    assert statuses == ["failed", "failed"]
    assert "look it up with list_appointments" in fake_client.requests[1][-1]["content"]


def test_cancellation_of_real_appointment_needs_confirmation(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,
    future_start: datetime,
) -> None:
    with TestClient(app) as client:
        slots = client.get(
            "/api/v1/availability",
            params={
                "location_id": "loc_a",
                "service_id": "svc_a",
                "date": future_start.date().isoformat(),
            },
            headers=development_headers(),
        )
        booked = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "client_id": "client_a",
                "service_id": "svc_a",
                "resource_id": "res_a",
                "starts_at": slots.json()["slots"][2]["starts_at"],
            },
        )
        appointment_id = booked.json()["id"]
        fake_client.replies = [
            tool_call(
                "update_appointment_status",
                {"appointment_id": appointment_id, "status": "no_show"},
            ),
            ChatMessage(content="Click Confirm."),
        ]
        response = ask(client, "Mark it no-show", role="front_desk")
        after = client.get(
            "/api/v1/appointments",
            params={"starts_after": "2000-01-01T00:00:00Z"},
            headers=development_headers(),
        )

    assert response.json()["actions"][0]["status"] == "needs_confirmation"
    assert next(a for a in after.json() if a["id"] == appointment_id)["status"] == "confirmed"


def test_insights_rates_are_labelled_as_percentages(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [tool_call("get_insights", {}), ChatMessage(content="Report")]
    with TestClient(app) as client:
        ask(client, "Utilization?", role="manager")

    payload = fake_client.requests[1][-1]["content"]
    assert '_rate": "' in payload
    assert '%"' in payload


def test_confirm_rejects_tools_that_do_not_need_confirmation(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/assistant/confirm",
            headers=development_headers(),
            json={"tool": "create_client", "arguments": {"first_name": "A", "last_name": "B"}},
        )

    assert response.status_code == 404


def test_assistant_requires_provider_configuration(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.configured = False
    with TestClient(app) as client:
        response = ask(client, "Hello")

    assert response.status_code == 503
    assert response.json()["detail"] == "Ask Auvora is not configured"


def test_assistant_rejects_guessed_location_ids(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [
        tool_call("list_resources", {"location_id": "harbor_recovery_club"}),
        ChatMessage(content="Let me use a real location."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Which rooms need attention?")

    assert response.status_code == 200
    assert "loc_a" in fake_client.requests[0][0]["content"]
    assert "Unknown location_id" in fake_client.requests[1][-1]["content"]


def test_assistant_finds_clients_by_full_name(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [
        tool_call(
            "create_client",
            {"first_name": "QA", "last_name": "AI Round2", "email": "qa.round2@example.com"},
        ),
        tool_call("search_clients", {"query": "QA AI Round2"}),
        ChatMessage(content="Found them."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Add QA AI Round2 and look them up")

    assert response.status_code == 200
    assert "qa.round2@example.com" in fake_client.requests[2][-1]["content"]


def test_roles_without_reports_are_told_to_refuse_revenue_totals(
    seeded_factory: sessionmaker[TenantSession], fake_client: FakeAssistantClient
) -> None:
    fake_client.replies = [ChatMessage(content="A manager can answer that.")]
    with TestClient(app) as client:
        ask(client, "What's revenue this month?", role="front_desk")
    fake_client.replies = [ChatMessage(content="$0 so far.")]
    with TestClient(app) as client:
        ask(client, "What's revenue this month?", role="owner")

    front_desk_prompt = fake_client.requests[0][0]["content"]
    owner_prompt = fake_client.requests[1][0]["content"]
    assert "cannot see business performance" in front_desk_prompt
    assert "cannot see business performance" not in owner_prompt
