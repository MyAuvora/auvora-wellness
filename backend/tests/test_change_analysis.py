from __future__ import annotations

import json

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


def test_explain_change_ranks_lead_sources(
    seeded_factory: sessionmaker[TenantSession],
    fake_client: FakeAssistantClient,  # noqa: F811
) -> None:
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc).date()
    start, end = (now - timedelta(days=1)).isoformat(), (now + timedelta(days=1)).isoformat()
    fake_client.replies = [
        tool_call(
            "explain_change",
            {"dataset": "leads", "start_date": start, "end_date": end, "breakdowns": ["source"]},
        ),
        ChatMessage(content="Website drove it."),
    ]
    with TestClient(app) as client:
        for source in ("website", "website", "social"):
            client.post(
                "/api/v1/leads",
                headers=development_headers(),
                json={"first_name": "A", "source": source},
            )
        ask(client, "Why are leads up today?")

    result = json.loads(fake_client.requests[1][-1]["content"])["result"]
    assert result["current_period"]["value"] == 3
    assert result["biggest_drivers_by"]["source"][0] == {
        "value": "website",
        "current": 2.0,
        "previous": 0.0,
        "change": 2.0,
    }
