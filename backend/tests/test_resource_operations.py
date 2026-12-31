from __future__ import annotations

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.authorization import Permission, role_has_permission
from app.database import TenantSession, bind_session_to_organization
from app.main import app
from app.models import (
    AppointmentStatus,
    AuditEvent,
    CommunicationKind,
    CommunicationMessage,
    OrganizationRole,
    Resource,
    ResourceStatus,
)


def development_headers(role: str = "owner", organization_id: str = "org_a") -> dict[str, str]:
    return {
        "X-Auvora-Dev-Organization": organization_id,
        "X-Auvora-Dev-Role": role,
        "X-Auvora-Dev-User": f"dev_{role}",
    }


def task_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "resource_id": "res_a",
        "task_type": "sanitation",
        "priority": "high",
        "title": "Sanitize float suite",
        "instructions": "Complete the approved sanitation checklist.",
        "blocks_booking": True,
    }
    payload.update(overrides)
    return payload


def appointment_payload(starts_at: datetime) -> dict[str, str]:
    return {
        "location_id": "loc_a",
        "client_id": "client_a",
        "service_id": "svc_a",
        "resource_id": "res_a",
        "starts_at": starts_at.isoformat(),
    }


def test_blocking_task_controls_resource_reopening_and_booking(
    seeded_factory: sessionmaker[TenantSession], future_start: datetime
) -> None:
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/resource-tasks",
            headers=development_headers(),
            json=task_payload(),
        )
        resources = client.get("/api/v1/resources", headers=development_headers())
        forced_reopen = client.patch(
            "/api/v1/resources/res_a",
            headers=development_headers(),
            json={"status": "available"},
        )
        blocked_booking = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=appointment_payload(future_start),
        )
        completed = client.patch(
            f"/api/v1/resource-tasks/{created.json()['id']}",
            headers=development_headers(),
            json={"status": "completed", "completion_notes": "Suite sanitized and reset"},
        )
        reopened_resources = client.get("/api/v1/resources", headers=development_headers())
        booked = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=appointment_payload(future_start),
        )

    assert created.status_code == 201
    assert created.json()["status"] == "open"
    assert (
        next(item for item in resources.json() if item["id"] == "res_a")["status"] == "maintenance"
    )
    assert forced_reopen.status_code == 409
    assert blocked_booking.status_code == 409
    assert completed.status_code == 200
    assert completed.json()["completed_by_user_id"] is None
    assert (
        next(item for item in reopened_resources.json() if item["id"] == "res_a")["status"]
        == "available"
    )
    assert booked.status_code == 201

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        actions = set(
            session.execute(
                select(AuditEvent.action).where(AuditEvent.entity_id == created.json()["id"])
            ).scalars()
        )
    assert actions == {"resource_task.create", "resource_task.update"}


def test_chemistry_task_requires_and_enforces_safe_measurements(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        missing_label = client.post(
            "/api/v1/resource-tasks",
            headers=development_headers(),
            json=task_payload(task_type="chemistry", measurement_label=""),
        )
        invalid_range = client.post(
            "/api/v1/resource-tasks",
            headers=development_headers(),
            json=task_payload(
                task_type="chemistry",
                measurement_label="Sanitizer",
                acceptable_min=4,
                acceptable_max=2,
            ),
        )
        created = client.post(
            "/api/v1/resource-tasks",
            headers=development_headers(),
            json=task_payload(
                task_type="chemistry",
                measurement_label="Sanitizer",
                measurement_unit="ppm",
                acceptable_min=2,
                acceptable_max=4,
            ),
        )
        missing_reading = client.patch(
            f"/api/v1/resource-tasks/{created.json()['id']}",
            headers=development_headers(),
            json={"status": "completed"},
        )
        completed = client.patch(
            f"/api/v1/resource-tasks/{created.json()['id']}",
            headers=development_headers(),
            json={
                "status": "completed",
                "measurement_value": 5.2,
                "completion_notes": "Reading exceeded the safe range",
            },
        )

    assert missing_label.status_code == 422
    assert invalid_range.status_code == 422
    assert missing_reading.status_code == 422
    assert completed.status_code == 200
    assert completed.json()["measurement_value"] == 5.2

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        resource = session.get(Resource, "res_a")
    assert resource is not None
    assert resource.status == ResourceStatus.OUT_OF_SERVICE


def test_resource_tasks_are_tenant_scoped_and_role_protected(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        cross_tenant = client.post(
            "/api/v1/resource-tasks",
            headers=development_headers(),
            json=task_payload(resource_id="res_b"),
        )
        tenant_b_task = client.post(
            "/api/v1/resource-tasks",
            headers=development_headers(organization_id="org_b"),
            json=task_payload(
                resource_id="res_b",
                title="Inspect sauna cabin",
                blocks_booking=False,
            ),
        )
        tenant_a_tasks = client.get("/api/v1/resource-tasks", headers=development_headers())
        client_list = client.get("/api/v1/resource-tasks", headers=development_headers("client"))
        client_create = client.post(
            "/api/v1/resource-tasks",
            headers=development_headers("client"),
            json=task_payload(),
        )

    assert cross_tenant.status_code == 404
    assert tenant_b_task.status_code == 201
    assert tenant_a_tasks.status_code == 200
    assert tenant_a_tasks.json() == []
    assert client_list.status_code == 403
    assert client_create.status_code == 403
    assert role_has_permission(OrganizationRole.MAINTENANCE, Permission.RESOURCE_OPERATE)
    assert role_has_permission(OrganizationRole.SPECIALIST, Permission.RESOURCE_OPERATE)
    assert role_has_permission(OrganizationRole.FRONT_DESK, Permission.RESOURCE_OPERATE)
    assert not role_has_permission(OrganizationRole.CLIENT, Permission.RESOURCE_OPERATE)


def test_task_filters_and_terminal_states(
    seeded_factory: sessionmaker[TenantSession],
) -> None:
    with TestClient(app) as client:
        created = client.post(
            "/api/v1/resource-tasks",
            headers=development_headers(),
            json=task_payload(blocks_booking=False, task_type="inspection"),
        )
        started = client.patch(
            f"/api/v1/resource-tasks/{created.json()['id']}",
            headers=development_headers(),
            json={"status": "in_progress"},
        )
        filtered = client.get(
            "/api/v1/resource-tasks",
            headers=development_headers(),
            params={"status": "in_progress", "task_type": "inspection"},
        )
        canceled = client.patch(
            f"/api/v1/resource-tasks/{created.json()['id']}",
            headers=development_headers(),
            json={"status": "canceled"},
        )
        terminal_edit = client.patch(
            f"/api/v1/resource-tasks/{created.json()['id']}",
            headers=development_headers(),
            json={"title": "Changed after cancellation"},
        )

    assert created.status_code == 201
    assert started.status_code == 200
    assert started.json()["started_at"] is not None
    assert [item["id"] for item in filtered.json()] == [created.json()["id"]]
    assert canceled.status_code == 200
    assert terminal_edit.status_code == 409


def test_final_turnaround_completion_queues_post_visit_messages(
    seeded_factory: sessionmaker[TenantSession],
    future_start: datetime,
) -> None:
    with TestClient(app) as client:
        booked = client.post(
            "/api/v1/appointments",
            headers=development_headers(),
            json=appointment_payload(future_start),
        )
        appointment_id = booked.json()["id"]
        for appointment_status in (
            AppointmentStatus.CHECKED_IN,
            AppointmentStatus.READY,
            AppointmentStatus.IN_SERVICE,
            AppointmentStatus.TURNAROUND_REQUIRED,
        ):
            transitioned = client.patch(
                f"/api/v1/appointments/{appointment_id}/status",
                headers=development_headers(),
                json={"status": appointment_status.value},
            )
            assert transitioned.status_code == 200
        tasks = client.get(
            "/api/v1/resource-tasks",
            headers=development_headers(),
        )
        turnaround_tasks = [
            task for task in tasks.json() if task["appointment_id"] == appointment_id
        ]
        completed = client.patch(
            f"/api/v1/resource-tasks/{turnaround_tasks[0]['id']}",
            headers=development_headers(),
            json={"status": "completed", "completion_notes": "Suite sanitized and reset"},
        )

    assert booked.status_code == 201
    assert len(turnaround_tasks) == 1
    assert completed.status_code == 200

    with seeded_factory() as session:
        bind_session_to_organization(session, "org_a")
        messages = list(
            session.execute(
                select(CommunicationMessage).where(
                    CommunicationMessage.appointment_id == appointment_id,
                    CommunicationMessage.kind == CommunicationKind.POST_VISIT,
                )
            ).scalars()
        )
    assert len(messages) == 2
    assert {message.automation_key for message in messages} == {
        f"appointment:{appointment_id}:post-visit:email",
        f"appointment:{appointment_id}:post-visit:sms",
    }
