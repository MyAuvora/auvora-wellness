from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import AuditEvent


def development_headers(role: str = "owner", organization_id: str = "org_a") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization_id,
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def create_required_form(
    client: TestClient,
    *,
    kind: str = "liability_waiver",
    name: str = "Studio Waiver",
    modality_id: str | None = None,
    requires_signature: bool = True,
) -> dict[str, object]:
    response = client.post(
        "/api/v1/form-templates",
        headers=development_headers(),
        json={
            "location_id": None,
            "modality_id": modality_id,
            "name": name,
            "kind": kind,
            "body": "Please review before participating.",
            "questions": [
                {
                    "key": "accepted",
                    "label": "I reviewed the studio guidance",
                    "type": "boolean",
                }
            ],
            "requires_signature": requires_signature,
            "required_before_booking": True,
            "valid_for_days": 90,
        },
    )
    assert response.status_code == 201
    return response.json()


def submit_form(
    client: TestClient,
    template_id: str,
    *,
    signed_name: str = "Maya Brooks",
) -> dict[str, object]:
    response = client.post(
        "/api/v1/clients/client_a/form-submissions",
        headers=development_headers("front_desk"),
        json={
            "template_id": template_id,
            "responses": {"accepted": True},
            "signed_name": signed_name,
        },
    )
    assert response.status_code == 201
    return response.json()


def test_waiver_submission_controls_booking_eligibility(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        template = create_required_form(client)
        blocked = client.get(
            "/api/v1/clients/client_a/eligibility",
            params={"service_id": "svc_a"},
            headers=development_headers(),
        )
        submission = submit_form(client, str(template["id"]))
        eligible = client.get(
            "/api/v1/clients/client_a/eligibility",
            params={"service_id": "svc_a"},
            headers=development_headers(),
        )
        safety = client.get(
            "/api/v1/clients/client_a/safety",
            headers=development_headers(),
        )

    assert blocked.status_code == 200
    assert blocked.json()["eligible"] is False
    assert blocked.json()["missing_template_ids"] == [template["id"]]
    assert submission["status"] == "complete"
    assert isinstance(submission["expires_at"], str)
    assert eligible.json()["eligible"] is True
    assert safety.status_code == 200
    assert safety.json()["submissions"][0]["signed_name"] == "Maya Brooks"


def test_waiver_rejects_declined_or_unknown_responses(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        template = create_required_form(client)
        declined = client.post(
            "/api/v1/clients/client_a/form-submissions",
            headers=development_headers("front_desk"),
            json={
                "template_id": template["id"],
                "responses": {"accepted": False},
                "signed_name": "Maya Brooks",
            },
        )
        unknown = client.post(
            "/api/v1/clients/client_a/form-submissions",
            headers=development_headers("front_desk"),
            json={
                "template_id": template["id"],
                "responses": {"accepted": True, "unexpected": True},
                "signed_name": "Maya Brooks",
            },
        )

    assert declined.status_code == 422
    assert "must be accepted" in declined.json()["detail"]
    assert unknown.status_code == 422
    assert "Unknown form responses" in unknown.json()["detail"]


def test_revised_form_requires_current_version_submission(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        template = create_required_form(client)
        submit_form(client, str(template["id"]))
        before_revision = client.get(
            "/api/v1/clients/client_a/eligibility",
            params={"service_id": "svc_a"},
            headers=development_headers(),
        )
        revision = client.patch(
            f"/api/v1/form-templates/{template['id']}",
            headers=development_headers(),
            json={"body": "Updated participation terms."},
        )
        after_revision = client.get(
            "/api/v1/clients/client_a/eligibility",
            params={"service_id": "svc_a"},
            headers=development_headers(),
        )

    assert before_revision.json()["eligible"] is True
    assert revision.status_code == 200
    assert revision.json()["version"] == 2
    assert revision.json()["id"] != template["id"]
    assert after_revision.json()["eligible"] is False
    assert after_revision.json()["missing_template_ids"] == [revision.json()["id"]]


def test_safety_screening_requires_review_before_booking(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        template = create_required_form(
            client,
            kind="safety_screening",
            name="Float Readiness",
            modality_id="mod_a",
            requires_signature=False,
        )
        submission = submit_form(client, str(template["id"]), signed_name="")
        blocked = client.get(
            "/api/v1/clients/client_a/eligibility",
            params={"service_id": "svc_a"},
            headers=development_headers(),
        )
        reviewed = client.patch(
            f"/api/v1/form-submissions/{submission['id']}/review",
            headers=development_headers("front_desk"),
            json={"status": "approved", "review_notes": "Studio guidance reviewed."},
        )
        eligible = client.get(
            "/api/v1/clients/client_a/eligibility",
            params={"service_id": "svc_a"},
            headers=development_headers(),
        )

    assert submission["status"] == "review_required"
    assert blocked.json()["eligible"] is False
    assert reviewed.status_code == 200
    assert reviewed.json()["status"] == "approved"
    assert eligible.json()["eligible"] is True


def test_blocking_flag_prevents_booking_until_resolved(
    seeded_factory: sessionmaker[TenantSession],
    future_start: datetime,
) -> None:
    with TestClient(app) as client:
        warning_flag = client.post(
            "/api/v1/clients/client_a/safety-flags",
            headers=development_headers("front_desk"),
            json={
                "modality_id": "mod_a",
                "severity": "warning",
                "reason": "Confirm hydration before the session.",
            },
        )
        warning_eligibility = client.get(
            "/api/v1/clients/client_a/eligibility",
            params={"service_id": "svc_a"},
            headers=development_headers(),
        )
        created_flag = client.post(
            "/api/v1/clients/client_a/safety-flags",
            headers=development_headers("front_desk"),
            json={
                "modality_id": "mod_a",
                "severity": "block",
                "reason": "Readiness review is required before float therapy.",
            },
        )
        blocked_booking = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "client_id": "client_a",
                "service_id": "svc_a",
                "resource_id": "res_a",
                "starts_at": future_start.isoformat(),
            },
        )
        resolved = client.patch(
            f"/api/v1/safety-flags/{created_flag.json()['id']}",
            headers=development_headers("front_desk"),
            json={"active": False},
        )
        booked = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "client_id": "client_a",
                "service_id": "svc_a",
                "resource_id": "res_a",
                "starts_at": future_start.isoformat(),
            },
        )

    assert warning_flag.status_code == 201
    assert warning_eligibility.json()["eligible"] is True
    assert warning_eligibility.json()["warnings"] == ["Confirm hydration before the session."]
    assert created_flag.status_code == 201
    assert blocked_booking.status_code == 409
    assert "Readiness review is required" in blocked_booking.json()["detail"]
    assert resolved.status_code == 200
    assert resolved.json()["active"] is False
    assert booked.status_code == 201


def test_form_and_flag_references_cannot_cross_tenants(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        cross_tenant_template = client.post(
            "/api/v1/form-templates",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "modality_id": "mod_b",
                "name": "Invalid Form",
                "kind": "readiness",
                "questions": [],
            },
        )
        cross_tenant_flag = client.post(
            "/api/v1/clients/client_a/safety-flags",
            headers=development_headers(),
            json={
                "modality_id": "mod_b",
                "severity": "warning",
                "reason": "Invalid cross-tenant flag",
            },
        )
        hidden_client = client.get(
            "/api/v1/clients/client_b/safety",
            headers=development_headers(),
        )

    assert cross_tenant_template.status_code == 404
    assert cross_tenant_flag.status_code == 404
    assert hidden_client.status_code == 404


def test_specialist_cannot_manage_safety_flags_and_actions_are_audited(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        denied = client.post(
            "/api/v1/clients/client_a/safety-flags",
            headers=development_headers("specialist"),
            json={
                "severity": "warning",
                "reason": "Specialist should not create this flag",
            },
        )
        created = client.post(
            "/api/v1/clients/client_a/safety-flags",
            headers=development_headers("front_desk"),
            json={
                "severity": "warning",
                "reason": "Confirm studio guidance before check-in.",
            },
        )

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        actions = set(session.execute(select(AuditEvent.action)).scalars())

    assert denied.status_code == 403
    assert created.status_code == 201
    assert "safety_flag.create" in actions


def test_location_scoped_submissions_are_hidden_outside_assignment(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        organization_template = create_required_form(client, name="Organization Waiver")
        submit_form(client, str(organization_template["id"]))
        location_template_response = client.post(
            "/api/v1/form-templates",
            headers=development_headers(),
            json={
                "location_id": "loc_a",
                "name": "Location Waiver",
                "kind": "liability_waiver",
                "questions": [
                    {
                        "key": "accepted",
                        "label": "I accept",
                        "type": "boolean",
                    }
                ],
                "requires_signature": True,
            },
        )
        location_template = location_template_response.json()
        location_submission = client.post(
            "/api/v1/clients/client_a/form-submissions",
            headers=development_headers(),
            json={
                "template_id": location_template["id"],
                "responses": {"accepted": True},
                "signed_name": "Maya Brooks",
            },
        )
        scoped_safety = client.get(
            "/api/v1/clients/client_a/safety",
            headers=development_headers("front_desk"),
        )

    assert location_template_response.status_code == 201
    assert location_submission.status_code == 201
    assert {template["id"] for template in scoped_safety.json()["templates"]} == {
        organization_template["id"]
    }
    assert {submission["template_id"] for submission in scoped_safety.json()["submissions"]} == {
        organization_template["id"]
    }


def test_client_role_cannot_access_url_addressed_safety_records(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    headers = development_headers(role="client")
    with TestClient(app) as client:
        safety_response = client.get("/api/v1/clients/client_a/safety", headers=headers)
        submission_response = client.post(
            "/api/v1/clients/client_a/form-submissions",
            headers=headers,
            json={"template_id": "unknown", "responses": {}},
        )

    assert safety_response.status_code == 403
    assert submission_response.status_code == 403
