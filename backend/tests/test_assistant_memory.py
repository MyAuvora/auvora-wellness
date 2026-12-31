from __future__ import annotations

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


def test_goals_and_notes_carry_into_briefing_and_later_chats(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    fake_client.replies = [
        tool_call("set_goal", {"metric": "new_leads", "target": 30}),
        tool_call("remember", {"note": "Keep answers under three sentences."}),
        ChatMessage(content="Saved."),
        ChatMessage(content="Hi."),
    ]
    with TestClient(app) as client:
        first = ask(client, "Our lead goal is 30 this month, and keep answers short.")
        ask(client, "Hello")
        briefing = client.get("/api/v1/assistant/briefing", headers=development_headers())
        front_desk = client.get(
            "/api/v1/assistant/briefing", headers=development_headers("front_desk")
        )

    assert [action["summary"] for action in first.json()["actions"]] == [
        "Set new leads goal to 30 for this month",
        "Remember: Keep answers under three sentences.",
    ]
    later_prompt = fake_client.requests[-1][0]["content"]
    assert "Keep answers under three sentences." in later_prompt
    assert "New leads 0 of 30" in later_prompt
    goal = briefing.json()["goals"][0]
    assert goal["goal"] == "New leads" and goal["target"] == 30
    assert "goals" not in front_desk.json()


def test_goal_month_must_be_a_real_month() -> None:
    import pytest
    from pydantic import ValidationError

    from app.assistant_memory import GoalSet

    with pytest.raises(ValidationError):
        GoalSet(metric="revenue", target=1000, month="2026-13")
    assert GoalSet(metric="revenue", target=1000, month="2026-12").month == "2026-12"
