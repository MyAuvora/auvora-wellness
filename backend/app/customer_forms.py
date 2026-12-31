"""Client-safe form validation and submission helpers."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from pydantic import TypeAdapter
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .audit import record_system_audit_event
from .models import (
    ClientFormSubmission,
    FormKind,
    FormSubmissionStatus,
    FormTemplate,
    Service,
    generate_id,
)
from .schemas import FormQuestion, PublicFormSubmission

QUESTION_ADAPTER = TypeAdapter(list[FormQuestion])
ACCEPTED_STATUSES = frozenset({FormSubmissionStatus.COMPLETE, FormSubmissionStatus.APPROVED})


def applicable_booking_forms(session: Session, service: Service) -> list[FormTemplate]:
    return list(
        session.execute(
            select(FormTemplate)
            .where(
                FormTemplate.active.is_(True),
                FormTemplate.required_before_booking.is_(True),
                or_(
                    FormTemplate.location_id.is_(None),
                    FormTemplate.location_id == service.location_id,
                ),
                or_(
                    FormTemplate.modality_id.is_(None),
                    FormTemplate.modality_id == service.modality_id,
                ),
            )
            .order_by(FormTemplate.name, FormTemplate.version.desc())
        ).scalars()
    )


def has_valid_submission(
    session: Session,
    *,
    client_id: str,
    template: FormTemplate,
) -> bool:
    submission = session.execute(
        select(ClientFormSubmission)
        .where(
            ClientFormSubmission.client_id == client_id,
            ClientFormSubmission.template_id == template.id,
            ClientFormSubmission.template_version == template.version,
        )
        .order_by(ClientFormSubmission.submitted_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if submission is None or submission.status not in ACCEPTED_STATUSES:
        return False
    if submission.expires_at is None:
        return True
    expires_at = submission.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at > datetime.now(timezone.utc)


def create_customer_form_submission(
    session: Session,
    *,
    organization_id: str,
    client_id: str,
    template: FormTemplate,
    request: PublicFormSubmission,
    actor: str,
    appointment_id: str | None = None,
) -> ClientFormSubmission:
    questions = QUESTION_ADAPTER.validate_json(template.questions)
    missing_keys = [
        question.key
        for question in questions
        if question.required and question.key not in request.responses
    ]
    if missing_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Missing required responses: " + ", ".join(missing_keys),
        )
    question_by_key = {question.key: question for question in questions}
    unknown_keys = sorted(set(request.responses) - set(question_by_key))
    if unknown_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unknown form responses: " + ", ".join(unknown_keys),
        )
    invalid_keys: list[str] = []
    for key, value in request.responses.items():
        question = question_by_key[key]
        if question.type == "boolean":
            if not isinstance(value, bool):
                invalid_keys.append(key)
        elif not isinstance(value, str) or (question.required and not value.strip()):
            invalid_keys.append(key)
    if invalid_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid form responses: " + ", ".join(invalid_keys),
        )
    declined_required_keys = [
        question.key
        for question in questions
        if question.required
        and question.type == "boolean"
        and request.responses.get(question.key) is False
    ]
    if template.kind == FormKind.LIABILITY_WAIVER and declined_required_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Required waiver acknowledgements must be accepted",
        )
    if template.requires_signature and not request.signed_name.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A signature is required",
        )

    submitted_at = datetime.now(timezone.utc)
    submission = ClientFormSubmission(
        id=generate_id("form_submission"),
        organization_id=organization_id,
        client_id=client_id,
        template_id=template.id,
        appointment_id=appointment_id,
        template_version=template.version,
        status=(
            FormSubmissionStatus.REVIEW_REQUIRED
            if template.kind in {FormKind.READINESS, FormKind.SAFETY_SCREENING}
            and (template.kind == FormKind.SAFETY_SCREENING or declined_required_keys)
            else FormSubmissionStatus.COMPLETE
        ),
        responses=json.dumps(request.responses, separators=(",", ":"), sort_keys=True),
        signed_name=request.signed_name.strip(),
        signed_at=submitted_at if request.signed_name.strip() else None,
        expires_at=(
            submitted_at + timedelta(days=template.valid_for_days)
            if template.valid_for_days is not None
            else None
        ),
        submitted_at=submitted_at,
    )
    session.add(submission)
    record_system_audit_event(
        session,
        organization_id=organization_id,
        actor=actor,
        action="form_submission.create",
        entity_type="form_submission",
        entity_id=submission.id,
        detail={"client_id": client_id, "template_id": template.id},
    )
    session.flush()
    return submission
