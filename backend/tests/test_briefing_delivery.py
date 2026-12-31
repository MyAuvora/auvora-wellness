from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import sessionmaker

from app import briefing_delivery
from app.communications import DeliveryResult
from app.config import Settings
from app.database import TenantSession, bind_session_to_organization
from app.delivery import ChannelRouter, TwilioSmsAdapter, delivery_adapter_for
from app.models import (
    CommunicationChannel,
    CommunicationMessage,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    UserAccount,
)


def sms_message() -> CommunicationMessage:
    return CommunicationMessage(
        id="msg_sms",
        organization_id="org_a",
        client_id="client_a",
        channel=CommunicationChannel.SMS,
        recipient="+15555550100",
        subject="",
        body="See you at 4.",
    )


def test_twilio_adapter_posts_form_with_basic_auth() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(201, json={"sid": "SM123"})

    adapter = TwilioSmsAdapter(
        "AC1", "token", "+15555550199", client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    result = adapter.send(sms_message())

    assert result == DeliveryResult(provider_message_id="twilio:SM123")
    assert captured[0].url == "https://api.twilio.com/2010-04-01/Accounts/AC1/Messages.json"
    assert captured[0].headers["Authorization"].startswith("Basic ")
    body = dict(item.split("=", 1) for item in captured[0].content.decode().split("&"))
    assert body["From"] == "%2B15555550199" and body["To"] == "%2B15555550100"


def test_live_mode_routes_sms_to_twilio_when_configured() -> None:
    settings = Settings(
        communications_delivery_mode="live",
        twilio_account_sid="AC1",
        twilio_auth_token="token",
        twilio_from_number="MG123",
    )
    assert isinstance(delivery_adapter_for(settings), ChannelRouter)


def test_morning_briefing_emails_owners_once(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    briefing_delivery._sent_keys.clear()
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"id": "re_1"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    settings = Settings(
        resend_api_key="re_key",
        communications_email_from="Auvora <briefing@wellness.myauvora.com>",
        briefing_delivery_hour=7,
    )
    with seeded_factory() as session:
        session.add(
            UserAccount(
                id="user_owner_b",
                clerk_user_id="clerk_owner_b",
                email="owner@example.invalid",
                full_name="Owner",
            )
        )
        session.flush()
        bind_session_to_organization(session, "org_a")
        session.add(
            OrganizationMembership(
                id="membership_owner_b",
                organization_id="org_a",
                user_id="user_owner_b",
                role=OrganizationRole.OWNER,
            )
        )
        session.flush()
        organization = session.get(Organization, "org_a")
        assert organization is not None
        tz_hour = datetime(2026, 11, 19, 7, 5).replace(tzinfo=None)
        from zoneinfo import ZoneInfo

        seven = tz_hour.replace(tzinfo=ZoneInfo(organization.timezone)).astimezone(timezone.utc)
        noon = seven.replace(hour=(seven.hour + 5) % 24)
        first = briefing_delivery.send_daily_briefings(
            session, organization, settings, client, seven
        )
        again = briefing_delivery.send_daily_briefings(
            session, organization, settings, client, seven
        )
        later = briefing_delivery.send_daily_briefings(
            session, organization, settings, client, noon
        )

    assert first >= 1 and again == 0 and later == 0
    sent = [json.loads(request.content) for request in captured]
    assert any(item["to"] == ["owner@example.invalid"] for item in sent)
    assert "Top things to do today" in sent[0]["text"] or "Today:" in sent[0]["text"]


def test_phone_numbers_are_normalized_for_twilio() -> None:
    import pytest

    from app.delivery import e164

    assert e164("(415) 555-0100") == "+14155550100"
    assert e164("1-415-555-0100") == "+14155550100"
    assert e164("+44 20 7946 0958") == "+442079460958"
    with pytest.raises(ValueError):
        e164("555-0100")
