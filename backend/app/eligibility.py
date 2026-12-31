"""Server-side client eligibility evaluation for recovery services."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models import (
    Client,
    ClientFormSubmission,
    ClientSafetyFlag,
    ClientStatus,
    FormSubmissionStatus,
    FormTemplate,
    SafetyFlagSeverity,
    Service,
)
from .schemas import EligibilityResponse

ACCEPTED_SUBMISSION_STATUSES = frozenset(
    {FormSubmissionStatus.COMPLETE, FormSubmissionStatus.APPROVED}
)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def evaluate_client_eligibility(
    session: Session,
    client: Client,
    service: Service,
) -> EligibilityResponse:
    now = datetime.now(timezone.utc)
    blocking_reasons: list[str] = []
    warnings: list[str] = []
    missing_template_ids: list[str] = []

    if client.status != ClientStatus.ACTIVE:
        blocking_reasons.append("Client account is not active.")

    required_templates = list(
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
    for template in required_templates:
        submission = session.execute(
            select(ClientFormSubmission)
            .where(
                ClientFormSubmission.client_id == client.id,
                ClientFormSubmission.template_id == template.id,
                ClientFormSubmission.template_version == template.version,
            )
            .order_by(ClientFormSubmission.submitted_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        is_valid = (
            submission is not None
            and submission.status in ACCEPTED_SUBMISSION_STATUSES
            and (submission.expires_at is None or _as_utc(submission.expires_at) > now)
        )
        if not is_valid:
            missing_template_ids.append(template.id)
            blocking_reasons.append(f"Complete {template.name} before booking.")

    flags = list(
        session.execute(
            select(ClientSafetyFlag).where(
                ClientSafetyFlag.client_id == client.id,
                ClientSafetyFlag.active.is_(True),
                or_(
                    ClientSafetyFlag.modality_id.is_(None),
                    ClientSafetyFlag.modality_id == service.modality_id,
                ),
                or_(
                    ClientSafetyFlag.expires_at.is_(None),
                    ClientSafetyFlag.expires_at > now,
                ),
            )
        ).scalars()
    )
    for flag in flags:
        if flag.severity == SafetyFlagSeverity.BLOCK:
            blocking_reasons.append(flag.reason)
        else:
            warnings.append(flag.reason)

    return EligibilityResponse(
        client_id=client.id,
        service_id=service.id,
        eligible=not blocking_reasons,
        blocking_reasons=blocking_reasons,
        warnings=warnings,
        missing_template_ids=missing_template_ids,
    )
