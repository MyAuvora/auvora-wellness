from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.assistant import ChatMessage
from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import CommunicationMessage
from tests.test_assistant import (
    FakeAssistantClient,
    ask,
    development_headers,
    fake_client,  # noqa: F401
    tool_call,
)


def test_owner_briefing_covers_the_business(seeded_factory: sessionmaker[TenantSession]) -> None:
    with TestClient(app) as client:
        owner = client.get("/api/v1/assistant/briefing", headers=development_headers())
        front_desk = client.get(
            "/api/v1/assistant/briefing", headers=development_headers("front_desk")
        )

    assert owner.status_code == 200, owner.text
    body = owner.json()
    for section in ("today", "yesterday", "revenue", "leads", "retention", "operations"):
        assert section in body
    assert isinstance(body["recommended_actions"], list)
    assert all(set(item) == {"level", "title", "detail", "ask"} for item in body["alerts"])
    assert front_desk.status_code == 200
    assert "revenue" not in front_desk.json()


def test_group_message_waits_for_confirm_and_lists_recipients(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    fake_client.replies = [
        tool_call(
            "message_client_group",
            {
                "filters": [{"field": "client_name", "op": "eq", "value": "Maya Brooks"}],
                "channel": "email",
                "subject": "We miss you",
                "body": "Hi {first_name}, book this week?",
            },
        ),
        ChatMessage(content="Click Confirm to send."),
    ]
    with TestClient(app) as client:
        response = ask(client, "Check in with Maya")
        action = response.json()["actions"][0]
        confirmed = client.post(
            "/api/v1/assistant/confirm",
            headers=development_headers(),
            json={"tool": action["tool"], "arguments": action["arguments"]},
        )

    assert action["status"] == "needs_confirmation"
    assert "1 client(s) (Maya Brooks)" in action["summary"]
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["ok"] is True
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        bodies = session.execute(
            select(CommunicationMessage.body).where(CommunicationMessage.client_id == "client_a")
        ).scalars()
        assert "Hi Maya, book this week?" in list(bodies)
