from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import messaging_setup
from app.config import get_settings
from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.messaging_setup import twilio_signature
from app.models import Client, ClientCommunicationPreference

URL = "https://api.example.test/api/v1/public/twilio/inbound"


def headers(role: str = "owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": "org_a",
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def test_status_reports_not_connected_and_test_send_is_refused(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        status = client.get("/api/v1/settings/messaging", headers=headers())
        refused = client.post(
            "/api/v1/settings/messaging/test",
            headers=headers(),
            json={"channel": "sms", "to": "(415) 555-0100"},
        )
        front_desk = client.post(
            "/api/v1/settings/messaging/test",
            headers=headers("front_desk"),
            json={"channel": "email", "to": "a@example.invalid"},
        )
    assert status.status_code == 200
    assert status.json()["email_connected"] is False
    assert status.json()["sms_connected"] is False
    assert refused.status_code == 409
    assert front_desk.status_code == 403


def test_twilio_stop_and_start_update_consent(
    seeded_factory: sessionmaker[TenantSession], monkeypatch
) -> None:
    settings = get_settings().model_copy(
        update={
            "twilio_account_sid": "AC1",
            "twilio_auth_token": "secret",
            "twilio_from_number": "MG1",
            "twilio_webhook_url": URL,
        }
    )
    monkeypatch.setattr(messaging_setup, "get_settings", lambda: settings)
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        maya = session.get(Client, "client_a")
        assert maya is not None
        maya.phone = "(415) 555-0100"
        session.commit()

    def post(body: str, signature: str | None = None):
        form = {"From": "+14155550100", "Body": body}
        sig = signature or twilio_signature("secret", URL, form)
        return client.post(
            "/api/v1/public/twilio/inbound", data=form, headers={"X-Twilio-Signature": sig}
        )

    def sms_enabled() -> bool:
        with seeded_factory() as session:
            bind_session_to_organization(session, "org_a")
            preference = session.execute(
                select(ClientCommunicationPreference).where(
                    ClientCommunicationPreference.client_id == "client_a"
                )
            ).scalar_one()
            return preference.sms_enabled

    with TestClient(app) as client:
        assert post("STOP", signature="forged").status_code == 403
        assert post(" stop ").status_code == 200
        assert sms_enabled() is False
        assert post("START").status_code == 200
        assert sms_enabled() is True

    with TestClient(app) as client:
        loaded = client.get(
            "/api/v1/communications/clients/client_a/preferences", headers=headers()
        ).json()
        assert post("STOP").status_code == 200
        stale = client.put(
            "/api/v1/communications/clients/client_a/preferences",
            headers=headers(),
            json={
                "email_enabled": False,
                "sms_enabled": True,
                "expected_updated_at": loaded["updated_at"],
            },
        )
        assert stale.status_code == 409
        assert sms_enabled() is False
