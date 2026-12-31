from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.communications import LocalDeliveryAdapter
from app.config import get_settings
from app.database import TenantSession, bind_session_to_organization
from app.delivery import (
    ChannelRouter,
    DemoDeliveryAdapter,
    ResendEmailAdapter,
    delivery_adapter_for,
    run_outbox_once,
)
from app.main import app
from app.models import CommunicationChannel, CommunicationMessage, CommunicationStatus


def development_headers(role: str = "owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": "org_a",
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def email_message(recipient: str = "client@example.com") -> CommunicationMessage:
    return CommunicationMessage(
        id="msg_1",
        channel=CommunicationChannel.EMAIL,
        recipient=recipient,
        subject="Visit details",
        body="See you soon.",
    )


def test_demo_adapter_marks_messages_delivered_without_a_provider() -> None:
    result = DemoDeliveryAdapter().send(email_message())

    assert result.provider_message_id.startswith("demo:")
    assert result.delivered is True
    with pytest.raises(ValueError):
        DemoDeliveryAdapter().send(email_message(recipient=" "))


def test_resend_adapter_posts_plain_text_email() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"id": "re_123"})

    adapter = ResendEmailAdapter(
        "re_key",
        "Harbor <studio@wellness.myauvora.com>",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    result = adapter.send(email_message())

    assert result.provider_message_id == "resend:re_123"
    assert captured[0].url == "https://api.resend.com/emails"
    assert captured[0].headers["Authorization"] == "Bearer re_key"
    assert captured[0].headers["Idempotency-Key"] == "msg_1"
    assert json.loads(captured[0].content) == {
        "from": "Harbor <studio@wellness.myauvora.com>",
        "to": ["client@example.com"],
        "subject": "Visit details",
        "text": "See you soon.",
    }


def test_resend_adapter_reports_rejections_as_delivery_failures() -> None:
    adapter = ResendEmailAdapter(
        "re_key",
        "studio@wellness.myauvora.com",
        client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(422))),
    )

    with pytest.raises(ValueError, match="rejected"):
        adapter.send(email_message())


def test_delivery_mode_selects_the_adapter() -> None:
    settings = get_settings()

    assert isinstance(delivery_adapter_for(settings), LocalDeliveryAdapter)
    assert isinstance(
        delivery_adapter_for(settings.model_copy(update={"communications_delivery_mode": "demo"})),
        DemoDeliveryAdapter,
    )
    assert isinstance(
        delivery_adapter_for(settings.model_copy(update={"communications_delivery_mode": "live"})),
        DemoDeliveryAdapter,
    )
    live = settings.model_copy(
        update={
            "communications_delivery_mode": "live",
            "resend_api_key": "re_key",
            "communications_email_from": "studio@wellness.myauvora.com",
        }
    )
    assert isinstance(delivery_adapter_for(live), ChannelRouter)


def test_outbox_worker_delivers_queued_messages_in_demo_mode(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        client.put(
            "/api/v1/communications/clients/client_a/preferences",
            headers=development_headers(),
            json={
                "email_enabled": True,
                "sms_enabled": False,
                "marketing_email_opt_in": False,
                "marketing_sms_opt_in": False,
            },
        )
        queued = client.post(
            "/api/v1/communications/messages",
            headers=development_headers(),
            json={
                "client_id": "client_a",
                "location_id": "loc_a",
                "channel": "email",
                "subject": "Visit details",
                "body": "Your session details are ready.",
            },
        )
    assert queued.json()["status"] == "queued"

    settings = get_settings().model_copy(update={"communications_delivery_mode": "demo"})
    sent, failed = run_outbox_once(settings)

    assert (sent, failed) == (1, 0)
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        message = session.execute(select(CommunicationMessage)).scalar_one()
    assert message.status == CommunicationStatus.DELIVERED
    assert message.provider_message_id is not None
    assert message.provider_message_id.startswith("demo:")
    assert run_outbox_once(settings) == (0, 0)
