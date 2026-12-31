from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.communications import (
    DeliveryResult,
    dispatch_due_messages,
    generate_due_automations,
    queue_appointment_notifications,
    queue_communication,
)
from app.database import TenantSession, bind_session_to_organization
from app.dependencies import Principal
from app.main import app
from app.models import (
    Appointment,
    AppointmentStatus,
    AuditEvent,
    Client,
    ClientCommunicationPreference,
    CommunicationChannel,
    CommunicationKind,
    CommunicationMessage,
    CommunicationStatus,
    CommunicationThread,
    FormKind,
    FormTemplate,
    OrganizationMembership,
    OrganizationRole,
    StaffProfile,
    UserAccount,
)


def development_headers(role: str = "owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": "org_a",
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def owner_principal() -> Principal:
    return Principal(
        organization_id="org_a",
        organization_slug="unwind-chiropractic",
        user_id="dev_owner",
        clerk_user_id="dev_owner",
        role=OrganizationRole.OWNER,
        location_ids=(),
        all_locations=True,
        development=True,
    )


def add_front_desk_user(seeded_factory: sessionmaker[TenantSession]) -> None:
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        session.add(
            UserAccount(
                id="user_front_desk",
                clerk_user_id="dev_front_desk",
                email="front.desk@example.invalid",
                full_name="Front Desk",
            )
        )
        session.flush()
        session.add(
            OrganizationMembership(
                id="membership_front_desk",
                organization_id="org_a",
                user_id="user_front_desk",
                role=OrganizationRole.FRONT_DESK,
            )
        )
        session.flush()
        session.add(
            StaffProfile(
                id="staff_front_desk",
                organization_id="org_a",
                location_id="loc_a",
                user_id="user_front_desk",
                display_name="Front Desk",
            )
        )
        session.commit()


def test_manual_messages_enforce_consent_and_dispatch_with_audit_history(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    add_front_desk_user(seeded_factory)
    with TestClient(app) as client:
        disabled = client.put(
            "/api/v1/communications/clients/client_a/preferences",
            headers=development_headers(),
            json={
                "email_enabled": False,
                "sms_enabled": False,
                "marketing_email_opt_in": False,
                "marketing_sms_opt_in": False,
            },
        )
        suppressed = client.post(
            "/api/v1/communications/messages",
            headers=development_headers("front_desk"),
            json={
                "client_id": "client_a",
                "location_id": "loc_a",
                "channel": "email",
                "subject": "Visit details",
                "body": "Your session details are ready.",
            },
        )
        enabled = client.put(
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
            headers=development_headers("front_desk"),
            json={
                "client_id": "client_a",
                "location_id": "loc_a",
                "channel": "email",
                "subject": "Visit details",
                "body": "Your session details are ready.",
            },
        )
        marketing_suppressed = client.post(
            "/api/v1/communications/messages",
            headers=development_headers("front_desk"),
            json={
                "client_id": "client_a",
                "location_id": "loc_a",
                "channel": "email",
                "subject": "New service",
                "body": "Try our newest recovery service.",
                "marketing": True,
            },
        )
        dispatched = client.post(
            "/api/v1/communications/dispatch",
            headers=development_headers(),
        )

    assert disabled.status_code == 200
    assert suppressed.status_code == 201
    assert suppressed.json()["status"] == "canceled"
    assert suppressed.json()["last_error"] == "Client opted out of email"
    assert enabled.status_code == 200
    assert queued.status_code == 201
    assert queued.json()["status"] == "queued"
    assert marketing_suppressed.status_code == 201
    assert marketing_suppressed.json()["status"] == "canceled"
    assert marketing_suppressed.json()["last_error"] == "Client has not opted into marketing email"
    assert dispatched.json() == {"sent": 1, "failed": 0}

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        messages = list(
            session.execute(
                select(CommunicationMessage).order_by(CommunicationMessage.created_at)
            ).scalars()
        )
        actions = set(session.execute(select(AuditEvent.action)).scalars())

    assert [message.status for message in messages] == [
        CommunicationStatus.CANCELED,
        CommunicationStatus.SENT,
        CommunicationStatus.CANCELED,
    ]
    assert messages[1].attempt_count == 1
    assert messages[1].provider_message_id.startswith("local:")
    assert {
        "communication.preference.update",
        "communication.suppress",
        "communication.queue",
        "communication.sent",
    }.issubset(actions)


def test_dispatch_rechecks_current_consent(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    add_front_desk_user(seeded_factory)
    with TestClient(app) as client:
        opted_in = client.put(
            "/api/v1/communications/clients/client_a/preferences",
            headers=development_headers(),
            json={
                "email_enabled": True,
                "sms_enabled": False,
                "marketing_email_opt_in": True,
                "marketing_sms_opt_in": False,
            },
        )
        queued = client.post(
            "/api/v1/communications/messages",
            headers=development_headers("front_desk"),
            json={
                "client_id": "client_a",
                "location_id": "loc_a",
                "channel": "email",
                "subject": "New service",
                "body": "Try our newest recovery service.",
                "marketing": True,
            },
        )
        opted_out = client.put(
            "/api/v1/communications/clients/client_a/preferences",
            headers=development_headers(),
            json={
                "email_enabled": False,
                "sms_enabled": False,
                "marketing_email_opt_in": False,
                "marketing_sms_opt_in": False,
            },
        )
        dispatched = client.post(
            "/api/v1/communications/dispatch",
            headers=development_headers(),
        )

    assert opted_in.status_code == 200
    assert queued.status_code == 201
    assert queued.json()["status"] == "queued"
    assert opted_out.status_code == 200
    assert dispatched.json() == {"sent": 0, "failed": 0}

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        message = session.get(CommunicationMessage, queued.json()["id"])
        assert message is not None
        assert message.status == CommunicationStatus.CANCELED
        assert message.attempt_count == 0
        assert message.last_error == "Client opted out of email"


def test_template_and_thread_api_lifecycle(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    add_front_desk_user(seeded_factory)
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/communications/templates",
            headers=development_headers("manager"),
            json={
                "key": "manual_followup",
                "name": "Manual follow-up",
                "channel": "email",
                "kind": "manual",
                "subject": "Thanks for visiting",
                "body": "Hi {{client_first_name}}, thanks for visiting {{studio_name}}.",
            },
        )
        template_id = created.json()["id"]
        updated = client.patch(
            f"/api/v1/communications/templates/{template_id}",
            headers=development_headers("manager"),
            json={"name": "Visit follow-up", "active": False},
        )
        templates = client.get(
            "/api/v1/communications/templates",
            headers=development_headers("front_desk"),
        )
        location_override = client.post(
            "/api/v1/communications/templates",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "key": "manual_followup",
                "name": "Location follow-up",
                "channel": "email",
                "kind": "manual",
                "subject": "Thanks for visiting this location",
                "body": "Thanks for visiting our location.",
            },
        )
        duplicate_global = client.post(
            "/api/v1/communications/templates",
            headers=development_headers(),
            json={
                "key": "manual_followup",
                "name": "Duplicate global follow-up",
                "channel": "email",
                "kind": "manual",
                "body": "Duplicate.",
            },
        )
        duplicate_location = client.post(
            "/api/v1/communications/templates",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "key": "manual_followup",
                "name": "Duplicate location follow-up",
                "channel": "email",
                "kind": "manual",
                "body": "Duplicate.",
            },
        )
        sent = client.post(
            "/api/v1/communications/messages",
            headers=development_headers("front_desk"),
            json={
                "client_id": "client_a",
                "location_id": "loc_a",
                "channel": "email",
                "body": "Your room is ready.",
            },
        )
        threads = client.get(
            "/api/v1/communications/threads",
            headers=development_headers("front_desk"),
        )
        thread_id = threads.json()[0]["id"]
        closed = client.patch(
            f"/api/v1/communications/threads/{thread_id}",
            headers=development_headers("front_desk"),
            json={"closed": True, "mark_read": True},
        )
        detail = client.get(
            f"/api/v1/communications/threads/{thread_id}",
            headers=development_headers("front_desk"),
        )

    assert created.status_code == 201
    assert updated.status_code == 200
    assert updated.json()["name"] == "Visit follow-up"
    assert updated.json()["active"] is False
    assert any(template["id"] == template_id for template in templates.json())
    assert location_override.status_code == 201
    assert duplicate_global.status_code == 409
    assert duplicate_location.status_code == 409
    assert sent.status_code == 201
    assert threads.status_code == 200
    assert closed.status_code == 200
    assert closed.json()["closed"] is True
    assert closed.json()["unread_count"] == 0
    assert detail.status_code == 200
    assert len(detail.json()["messages"]) == 1


def test_booking_confirmation_and_cancellation_are_idempotent(
    seeded_factory: sessionmaker[TenantSession],
    future_start: datetime,
) -> None:
    payload = {
        "location_id": "loc_a",
        "client_id": "client_a",
        "service_id": "svc_a",
        "resource_id": "res_a",
        "starts_at": future_start.isoformat(),
    }
    with TestClient(app) as client:
        booked = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=payload,
        )
        appointment_id = booked.json()["id"]
        canceled = client.patch(
            f"/api/v1/appointments/{appointment_id}/status",
            headers=development_headers(),
            json={"status": "canceled"},
        )

    assert booked.status_code == 201
    assert canceled.status_code == 200

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        appointment = session.get(Appointment, appointment_id)
        assert appointment is not None
        duplicate = queue_appointment_notifications(
            session,
            appointment=appointment,
            kind=CommunicationKind.APPOINTMENT_CONFIRMATION,
            key_suffix="confirmation",
            actor="test",
        )
        messages = list(
            session.execute(
                select(CommunicationMessage).where(
                    CommunicationMessage.appointment_id == appointment_id
                )
            ).scalars()
        )

    assert duplicate.duplicates == 2
    assert len(messages) == 4
    assert {message.kind for message in messages} == {
        CommunicationKind.APPOINTMENT_CONFIRMATION,
        CommunicationKind.APPOINTMENT_CANCELLATION,
    }


def test_completing_an_appointment_queues_post_visit_follow_up(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        session.add(
            Appointment(
                id="appt_completed",
                organization_id="org_a",
                location_id="loc_a",
                client_id="client_a",
                service_id="svc_a",
                status=AppointmentStatus.TURNAROUND_REQUIRED,
                starts_at=now - timedelta(hours=2),
                ends_at=now - timedelta(hours=1),
            )
        )
        session.commit()

    with TestClient(app) as client:
        completed = client.patch(
            "/api/v1/appointments/appt_completed/status",
            headers=development_headers(),
            json={"status": "completed"},
        )

    assert completed.status_code == 200
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        messages = list(
            session.execute(
                select(CommunicationMessage).where(
                    CommunicationMessage.appointment_id == "appt_completed"
                )
            ).scalars()
        )

    assert len(messages) == 2
    assert {message.kind for message in messages} == {CommunicationKind.POST_VISIT}


def test_due_automations_queue_reminders_and_incomplete_intake_once(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        session.add(
            FormTemplate(
                id="required_waiver",
                organization_id="org_a",
                location_id="loc_a",
                modality_id="mod_a",
                name="Required waiver",
                kind=FormKind.LIABILITY_WAIVER,
                version=1,
                body="Required before arrival",
                questions="[]",
                required_before_booking=True,
            )
        )
        session.add(
            Appointment(
                id="appt_reminder",
                organization_id="org_a",
                location_id="loc_a",
                client_id="client_a",
                service_id="svc_a",
                status=AppointmentStatus.CONFIRMED,
                starts_at=now + timedelta(hours=24),
                ends_at=now + timedelta(hours=25),
            )
        )
        session.flush()
        first = generate_due_automations(session, owner_principal(), now=now)
        second = generate_due_automations(session, owner_principal(), now=now)
        messages = list(
            session.execute(
                select(CommunicationMessage).where(
                    CommunicationMessage.appointment_id == "appt_reminder"
                )
            ).scalars()
        )

    assert first.queued == 2
    assert first.suppressed == 2
    assert second.duplicates == 4
    assert len(messages) == 4
    assert {message.kind for message in messages} == {
        CommunicationKind.APPOINTMENT_REMINDER,
        CommunicationKind.INTAKE_REMINDER,
    }


class FailingAdapter:
    def send(self, _message: CommunicationMessage) -> DeliveryResult:
        raise ValueError("Temporary provider failure")


def test_failed_delivery_can_be_retried(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    add_front_desk_user(seeded_factory)
    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        result = queue_communication(
            session,
            organization_id="org_a",
            client_id="client_a",
            location_id="loc_a",
            channel=CommunicationChannel.EMAIL,
            kind=CommunicationKind.MANUAL,
            subject="Provider test",
            body="Test provider failure handling.",
            marketing=False,
        )
        sent, failed = dispatch_due_messages(
            session,
            owner_principal(),
            adapter=FailingAdapter(),
        )
        session.commit()
        message_id = result.message.id

    assert (sent, failed) == (0, 1)

    with TestClient(app) as client:
        retried = client.post(
            f"/api/v1/communications/messages/{message_id}/retry",
            headers=development_headers("front_desk"),
        )
        dispatched = client.post(
            "/api/v1/communications/dispatch",
            headers=development_headers(),
        )

    assert retried.status_code == 200
    assert retried.json()["status"] == "queued"
    assert dispatched.json() == {"sent": 1, "failed": 0}

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        message = session.get(CommunicationMessage, message_id)
        actions = list(
            session.execute(
                select(AuditEvent.action).where(AuditEvent.entity_id == message_id)
            ).scalars()
        )

    assert message is not None
    assert message.status is CommunicationStatus.SENT
    assert message.attempt_count == 2
    assert "communication.delivery_failed" in actions
    assert "communication.retry" in actions
    assert "communication.sent" in actions


def test_communication_permissions_and_tenant_constraints(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    add_front_desk_user(seeded_factory)
    with TestClient(app) as client:
        maintenance_read = client.get(
            "/api/v1/communications/threads",
            headers=development_headers("maintenance"),
        )
        front_desk_template = client.post(
            "/api/v1/communications/templates",
            headers=development_headers("front_desk"),
            json={
                "key": "manual_followup",
                "name": "Manual follow-up",
                "channel": "email",
                "kind": "manual",
                "body": "Thanks for visiting.",
            },
        )
        front_desk_send = client.post(
            "/api/v1/communications/messages",
            headers=development_headers("front_desk"),
            json={
                "client_id": "client_a",
                "location_id": "loc_a",
                "channel": "email",
                "body": "Your room is ready.",
            },
        )

    assert maintenance_read.status_code == 403
    assert front_desk_template.status_code == 403
    assert front_desk_send.status_code == 201

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        session.add(
            CommunicationThread(
                id="cross_tenant_thread",
                organization_id="org_a",
                client_id="client_b",
                location_id="loc_a",
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()


def test_communication_rows_are_tenant_scoped(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    for organization_id, client_id, location_id in (
        ("org_a", "client_a", "loc_a"),
        ("org_b", "client_b", "loc_b"),
    ):
        with seeded_factory() as session:
            bind_session_to_organization(session, organization_id)
            queue_communication(
                session,
                organization_id=organization_id,
                client_id=client_id,
                location_id=location_id,
                channel=CommunicationChannel.EMAIL,
                kind=CommunicationKind.MANUAL,
                subject="Tenant test",
                body="Tenant-scoped message.",
                marketing=False,
            )
            session.commit()

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        messages = list(session.execute(select(CommunicationMessage)).scalars())
        threads = list(session.execute(select(CommunicationThread)).scalars())
        preferences = list(session.execute(select(ClientCommunicationPreference)).scalars())
        client_ids = {client.id for client in session.execute(select(Client)).scalars()}

    assert {message.client_id for message in messages} == {"client_a"}
    assert {thread.client_id for thread in threads} == {"client_a"}
    assert {preference.client_id for preference in preferences} == {"client_a"}
    assert client_ids == {"client_a"}


def test_edited_template_draft_is_sent_and_threads_match_full_name(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        template = client.post(
            "/api/v1/communications/templates",
            headers=development_headers("manager"),
            json={
                "key": "manual_reply",
                "name": "Reply",
                "channel": "email",
                "kind": "manual",
                "subject": "Template subject",
                "body": "Template body for {{client_first_name}}.",
                "marketing": True,
            },
        )
        sent = client.post(
            "/api/v1/communications/messages",
            headers=development_headers(),
            json={
                "client_id": "client_a",
                "location_id": "loc_a",
                "channel": "email",
                "template_id": template.json()["id"],
                "subject": "Edited subject",
                "body": "Edited body for {{client_first_name}}.",
            },
        )
        full_name = client.get(
            "/api/v1/communications/threads",
            headers=development_headers(),
            params={"query": "Maya Brooks"},
        )
        mismatch = client.get(
            "/api/v1/communications/threads",
            headers=development_headers(),
            params={"query": "Maya Lee"},
        )
        clients = client.get(
            "/api/v1/clients", headers=development_headers(), params={"query": "maya brooks"}
        )

    assert template.status_code == 201
    assert sent.status_code == 201
    assert sent.json()["subject"] == "Edited subject"
    assert sent.json()["body"] == "Edited body for Maya."
    assert sent.json()["template_id"] == template.json()["id"]
    assert sent.json()["marketing"] is True
    assert [thread["client_id"] for thread in full_name.json()] == ["client_a"]
    assert mismatch.json() == []
    assert [row["id"] for row in clients.json()] == ["client_a"]


def test_dashboard_excludes_canceled_and_no_show_appointments(
    seeded_factory: sessionmaker[TenantSession],
    future_start: datetime,
) -> None:
    payload = {
        "location_id": "loc_a",
        "client_id": "client_a",
        "service_id": "svc_a",
        "resource_id": "res_a",
    }
    with TestClient(app) as client:
        kept = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json={**payload, "starts_at": future_start.isoformat()},
        )
        canceled = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json={**payload, "starts_at": (future_start + timedelta(hours=3)).isoformat()},
        )
        client.patch(
            f"/api/v1/appointments/{canceled.json()['id']}/status",
            headers=development_headers(),
            json={"status": "canceled"},
        )
        dashboard = client.get("/api/v1/dashboard", headers=development_headers())

    upcoming_kpi = next(
        metric for metric in dashboard.json()["metrics"] if metric["label"] == "Upcoming sessions"
    )
    assert kept.status_code == 201
    assert canceled.status_code == 201
    assert [row["id"] for row in dashboard.json()["upcoming"]] == [kept.json()["id"]]
    assert upcoming_kpi["value"] == 1
