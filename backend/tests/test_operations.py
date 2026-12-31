from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import TenantSession
from app.main import app


def development_headers(role: str = "owner") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": "org_a",
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def appointment_payload(starts_at: str) -> dict[str, str]:
    return {
        "location_id": "loc_a",
        "client_id": "client_a",
        "service_id": "svc_a",
        "resource_id": "res_a",
        "starts_at": starts_at,
    }


def test_availability_honors_buffers_and_existing_reservations(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    booking_date = future_start.date().isoformat()
    with TestClient(app) as client:
        initial = client.get(
            f"/api/v1/availability?location_id=loc_a&service_id=svc_a&date={booking_date}",
            headers=development_headers(),
        )
        selected_slot = initial.json()["slots"][4]
        booked = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=appointment_payload(selected_slot["starts_at"]),
        )
        updated = client.get(
            f"/api/v1/availability?location_id=loc_a&service_id=svc_a&date={booking_date}",
            headers=development_headers(),
        )

    assert initial.status_code == 200
    assert initial.json()["timezone"] == "America/New_York"
    assert initial.json()["slots"][0]["resource_ids"] == ["res_a"]
    assert booked.status_code == 201
    updated_starts = {slot["starts_at"] for slot in updated.json()["slots"]}
    assert selected_slot["starts_at"] not in updated_starts


def test_availability_cannot_cross_tenants(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    with TestClient(app) as client:
        response = client.get(
            "/api/v1/availability",
            headers=development_headers(),
            params={
                "location_id": "loc_a",
                "service_id": "svc_b",
                "date": future_start.date().isoformat(),
            },
        )

    assert response.status_code == 404


def test_appointment_lifecycle_enforces_transitions(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    with TestClient(app) as client:
        booked = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=appointment_payload(future_start.isoformat()),
        )
        appointment_id = booked.json()["id"]
        invalid = client.patch(
            f"/api/v1/appointments/{appointment_id}/status",
            headers=development_headers(),
            json={"status": "completed"},
        )
        responses = []
        for appointment_status in (
            "checked_in",
            "ready",
            "in_service",
            "turnaround_required",
        ):
            responses.append(
                client.patch(
                    f"/api/v1/appointments/{appointment_id}/status",
                    headers=development_headers(),
                    json={"status": appointment_status},
                )
            )
        premature_completion = client.patch(
            f"/api/v1/appointments/{appointment_id}/status",
            headers=development_headers(),
            json={"status": "completed"},
        )
        tasks = client.get(
            "/api/v1/resource-tasks",
            headers=development_headers(),
            params={"resource_id": "res_a"},
        )
        completed_task = client.patch(
            f"/api/v1/resource-tasks/{tasks.json()[0]['id']}",
            headers=development_headers(),
            json={"status": "completed", "completion_notes": "Cleaned and reset"},
        )
        appointments = client.get(
            "/api/v1/appointments",
            headers=development_headers(),
        )

    assert booked.status_code == 201
    assert invalid.status_code == 409
    assert [response.status_code for response in responses] == [200, 200, 200, 200]
    assert premature_completion.status_code == 409
    assert tasks.status_code == 200
    assert tasks.json()[0]["task_type"] == "turnaround"
    assert completed_task.status_code == 200
    assert completed_task.json()["status"] == "completed"
    completed_appointment = next(
        item for item in appointments.json() if item["id"] == appointment_id
    )
    assert completed_appointment["status"] == "completed"


def test_canceling_appointment_releases_resource_reservation(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    with TestClient(app) as client:
        first = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=appointment_payload(future_start.isoformat()),
        )
        canceled = client.patch(
            f"/api/v1/appointments/{first.json()['id']}/status",
            headers=development_headers(),
            json={"status": "canceled"},
        )
        replacement = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=appointment_payload(future_start.isoformat()),
        )

    assert first.status_code == 201
    assert canceled.status_code == 200
    assert replacement.status_code == 201


def test_specialist_cannot_perform_front_desk_transition(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    with TestClient(app) as client:
        booked = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=appointment_payload(future_start.isoformat()),
        )
        response = client.patch(
            f"/api/v1/appointments/{booked.json()['id']}/status",
            headers=development_headers("specialist"),
            json={"status": "checked_in"},
        )

    assert response.status_code == 403
