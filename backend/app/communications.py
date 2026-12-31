"""Consent-aware communication queue and provider-neutral delivery workflows."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .audit import record_audit_event, record_system_audit_event
from .dependencies import Principal
from .eligibility import evaluate_client_eligibility
from .models import (
    Appointment,
    AppointmentStatus,
    Client,
    ClientCommunicationPreference,
    CommunicationChannel,
    CommunicationDirection,
    CommunicationKind,
    CommunicationMessage,
    CommunicationStatus,
    CommunicationTemplate,
    CommunicationThread,
    Location,
    Organization,
    Service,
    generate_id,
    utcnow,
)


@dataclass(frozen=True)
class DeliveryResult:
    provider_message_id: str
    delivered: bool = False


class DeliveryAdapter(Protocol):
    def send(self, message: CommunicationMessage) -> DeliveryResult: ...


class LocalDeliveryAdapter:
    """Development adapter that records a handoff without contacting a provider."""

    def send(self, message: CommunicationMessage) -> DeliveryResult:
        if not message.recipient.strip():
            raise ValueError("Recipient is unavailable")
        return DeliveryResult(provider_message_id=f"local:{uuid.uuid4()}")


@dataclass(frozen=True)
class QueueResult:
    message: CommunicationMessage
    duplicate: bool
    suppressed: bool


@dataclass(frozen=True)
class AutomationResult:
    queued: int = 0
    suppressed: int = 0
    duplicates: int = 0

    def add(self, result: QueueResult) -> AutomationResult:
        return AutomationResult(
            queued=self.queued + int(not result.duplicate and not result.suppressed),
            suppressed=self.suppressed + int(not result.duplicate and result.suppressed),
            duplicates=self.duplicates + int(result.duplicate),
        )


FALLBACK_TEMPLATES: dict[tuple[CommunicationKind, CommunicationChannel], tuple[str, str]] = {
    (
        CommunicationKind.APPOINTMENT_CONFIRMATION,
        CommunicationChannel.EMAIL,
    ): (
        "Your {{studio_name}} appointment is confirmed",
        "Hi {{client_first_name}}, your {{service_name}} session is confirmed for "
        "{{appointment_start}} at {{location_name}}.",
    ),
    (
        CommunicationKind.APPOINTMENT_CONFIRMATION,
        CommunicationChannel.SMS,
    ): (
        "",
        "{{studio_name}}: Your {{service_name}} session is confirmed for "
        "{{appointment_start}} at {{location_name}}.",
    ),
    (
        CommunicationKind.APPOINTMENT_REMINDER,
        CommunicationChannel.EMAIL,
    ): (
        "Reminder: your {{studio_name}} appointment",
        "Hi {{client_first_name}}, this is a reminder for your {{service_name}} session "
        "at {{appointment_start}}.",
    ),
    (
        CommunicationKind.APPOINTMENT_REMINDER,
        CommunicationChannel.SMS,
    ): (
        "",
        "{{studio_name}} reminder: {{service_name}} at {{appointment_start}}.",
    ),
    (
        CommunicationKind.APPOINTMENT_CANCELLATION,
        CommunicationChannel.EMAIL,
    ): (
        "Your {{studio_name}} appointment was canceled",
        "Hi {{client_first_name}}, your {{service_name}} session scheduled for "
        "{{appointment_start}} has been canceled.",
    ),
    (
        CommunicationKind.APPOINTMENT_CANCELLATION,
        CommunicationChannel.SMS,
    ): (
        "",
        "{{studio_name}}: Your {{service_name}} session at {{appointment_start}} was canceled.",
    ),
    (
        CommunicationKind.INTAKE_REMINDER,
        CommunicationChannel.EMAIL,
    ): (
        "Complete your forms before your visit",
        "Hi {{client_first_name}}, please complete your waiver and readiness forms before "
        "your {{service_name}} session at {{appointment_start}}.",
    ),
    (
        CommunicationKind.INTAKE_REMINDER,
        CommunicationChannel.SMS,
    ): (
        "",
        "{{studio_name}}: Please complete your required forms before {{appointment_start}}.",
    ),
    (
        CommunicationKind.POST_VISIT,
        CommunicationChannel.EMAIL,
    ): (
        "How was your visit to {{studio_name}}?",
        "Thanks for visiting, {{client_first_name}}. We hope you enjoyed your "
        "{{service_name}} session.",
    ),
    (
        CommunicationKind.POST_VISIT,
        CommunicationChannel.SMS,
    ): (
        "",
        "Thanks for visiting {{studio_name}}, {{client_first_name}}. We hope you feel restored.",
    ),
    (
        CommunicationKind.CREDIT_ALERT,
        CommunicationChannel.EMAIL,
    ): (
        "Your {{studio_name}} account was updated",
        "Hi {{client_first_name}}, {{account_update}}",
    ),
    (
        CommunicationKind.CREDIT_ALERT,
        CommunicationChannel.SMS,
    ): ("", "{{studio_name}}: {{account_update}}"),
    (
        CommunicationKind.RECEIPT,
        CommunicationChannel.EMAIL,
    ): ("Your {{studio_name}} receipt", "Hi {{client_first_name}}, thanks for your purchase."),
    (
        CommunicationKind.RECEIPT,
        CommunicationChannel.SMS,
    ): ("", "{{studio_name}}: thanks for your purchase."),
}


def ensure_preference(session: Session, client: Client) -> ClientCommunicationPreference:
    preference = session.execute(
        select(ClientCommunicationPreference).where(
            ClientCommunicationPreference.organization_id == client.organization_id,
            ClientCommunicationPreference.client_id == client.id,
        )
    ).scalar_one_or_none()
    if preference is not None:
        return preference
    preference = ClientCommunicationPreference(
        id=generate_id("comm_pref"),
        organization_id=client.organization_id,
        client_id=client.id,
        email_enabled=bool(client.email.strip()),
        sms_enabled=False,
        marketing_email_opt_in=False,
        marketing_sms_opt_in=False,
    )
    session.add(preference)
    session.flush()
    return preference


def get_or_create_thread(
    session: Session,
    *,
    client: Client,
    location_id: str,
) -> CommunicationThread:
    thread = session.execute(
        select(CommunicationThread).where(
            CommunicationThread.organization_id == client.organization_id,
            CommunicationThread.client_id == client.id,
            CommunicationThread.location_id == location_id,
        )
    ).scalar_one_or_none()
    if thread is not None:
        return thread
    thread = CommunicationThread(
        id=generate_id("thread"),
        organization_id=client.organization_id,
        client_id=client.id,
        location_id=location_id,
        subject=f"{client.first_name} {client.last_name}",
    )
    session.add(thread)
    session.flush()
    return thread


def _render(content: str, values: dict[str, str]) -> str:
    rendered = content
    for key, value in values.items():
        rendered = rendered.replace("{{" + key + "}}", value)
    return rendered


def _template_content(
    session: Session,
    *,
    organization_id: str,
    location_id: str,
    kind: CommunicationKind,
    channel: CommunicationChannel,
) -> tuple[CommunicationTemplate | None, str, str, bool]:
    templates = list(
        session.execute(
            select(CommunicationTemplate)
            .where(
                CommunicationTemplate.organization_id == organization_id,
                CommunicationTemplate.kind == kind,
                CommunicationTemplate.channel == channel,
                CommunicationTemplate.active.is_(True),
                or_(
                    CommunicationTemplate.location_id == location_id,
                    CommunicationTemplate.location_id.is_(None),
                ),
            )
            .order_by(CommunicationTemplate.location_id.is_(None))
        ).scalars()
    )
    if templates:
        template = templates[0]
        return template, template.subject, template.body, template.marketing
    subject, body = FALLBACK_TEMPLATES[(kind, channel)]
    return None, subject, body, False


def _message_values(
    session: Session,
    *,
    client: Client,
    location: Location,
    appointment: Appointment | None,
    extra_values: dict[str, str] | None,
) -> dict[str, str]:
    organization = session.get(Organization, client.organization_id)
    service = session.get(Service, appointment.service_id) if appointment is not None else None
    appointment_start = appointment.starts_at if appointment is not None else None
    if appointment_start is not None and appointment_start.tzinfo is None:
        appointment_start = appointment_start.replace(tzinfo=timezone.utc)
    values = {
        "client_first_name": client.first_name,
        "client_name": f"{client.first_name} {client.last_name}",
        "studio_name": organization.name if organization is not None else "Auvora Wellness",
        "location_name": location.name,
        "service_name": service.name if service is not None else "recovery",
        "appointment_start": appointment_start.astimezone(ZoneInfo(location.timezone)).strftime(
            "%b %-d at %-I:%M %p"
        )
        if appointment_start is not None
        else "",
        "account_update": "",
    }
    values.update(extra_values or {})
    return values


def _recipient_and_suppression(
    client: Client,
    preference: ClientCommunicationPreference,
    *,
    channel: CommunicationChannel,
    marketing: bool,
) -> tuple[str, str]:
    if channel == CommunicationChannel.EMAIL:
        if not client.email.strip():
            return "", "Client has no email address"
        if not preference.email_enabled:
            return client.email, "Client opted out of email"
        if marketing and not preference.marketing_email_opt_in:
            return client.email, "Client has not opted into marketing email"
        return client.email, ""
    if not client.phone.strip():
        return "", "Client has no mobile number"
    if not preference.sms_enabled:
        return client.phone, "Client opted out of SMS"
    if marketing and not preference.marketing_sms_opt_in:
        return client.phone, "Client has not opted into marketing SMS"
    return client.phone, ""


def queue_communication(
    session: Session,
    *,
    organization_id: str,
    client_id: str,
    location_id: str,
    channel: CommunicationChannel,
    kind: CommunicationKind,
    automation_key: str | None = None,
    appointment_id: str | None = None,
    template_id: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    marketing: bool | None = None,
    created_by_user_id: str | None = None,
    scheduled_for: datetime | None = None,
    extra_values: dict[str, str] | None = None,
) -> QueueResult:
    if automation_key is not None:
        existing = session.execute(
            select(CommunicationMessage).where(
                CommunicationMessage.organization_id == organization_id,
                CommunicationMessage.automation_key == automation_key,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return QueueResult(
                message=existing,
                duplicate=True,
                suppressed=existing.status == CommunicationStatus.CANCELED,
            )

    client = session.execute(
        select(Client).where(Client.organization_id == organization_id, Client.id == client_id)
    ).scalar_one()
    location = session.execute(
        select(Location).where(
            Location.organization_id == organization_id,
            Location.id == location_id,
        )
    ).scalar_one()
    appointment = (
        session.execute(
            select(Appointment).where(
                Appointment.organization_id == organization_id,
                Appointment.id == appointment_id,
            )
        ).scalar_one()
        if appointment_id is not None
        else None
    )
    preference = ensure_preference(session, client)
    thread = get_or_create_thread(session, client=client, location_id=location_id)

    template: CommunicationTemplate | None = None
    if template_id is not None:
        template = session.execute(
            select(CommunicationTemplate).where(
                CommunicationTemplate.organization_id == organization_id,
                CommunicationTemplate.id == template_id,
                CommunicationTemplate.channel == channel,
                CommunicationTemplate.active.is_(True),
                or_(
                    CommunicationTemplate.location_id == location_id,
                    CommunicationTemplate.location_id.is_(None),
                ),
            )
        ).scalar_one()
        resolved_subject = template.subject if subject is None else subject
        resolved_body = template.body if body is None else body
        resolved_marketing = template.marketing or bool(marketing)
    elif subject is None or body is None or marketing is None:
        template, default_subject, default_body, default_marketing = _template_content(
            session,
            organization_id=organization_id,
            location_id=location_id,
            kind=kind,
            channel=channel,
        )
        resolved_subject = default_subject if subject is None else subject
        resolved_body = default_body if body is None else body
        resolved_marketing = default_marketing if marketing is None else marketing
    else:
        resolved_subject = subject
        resolved_body = body
        resolved_marketing = marketing

    values = _message_values(
        session,
        client=client,
        location=location,
        appointment=appointment,
        extra_values=extra_values,
    )
    recipient, suppression_reason = _recipient_and_suppression(
        client,
        preference,
        channel=channel,
        marketing=resolved_marketing,
    )
    now = utcnow()
    message = CommunicationMessage(
        id=generate_id("message"),
        organization_id=organization_id,
        thread_id=thread.id,
        client_id=client.id,
        appointment_id=appointment_id,
        template_id=template.id if template is not None else template_id,
        direction=CommunicationDirection.OUTBOUND,
        channel=channel,
        kind=kind,
        status=CommunicationStatus.CANCELED if suppression_reason else CommunicationStatus.QUEUED,
        marketing=resolved_marketing,
        subject=_render(resolved_subject, values),
        body=_render(resolved_body, values),
        recipient=recipient,
        automation_key=automation_key,
        scheduled_for=scheduled_for or now,
        last_error=suppression_reason,
        created_by_user_id=created_by_user_id,
    )
    thread.last_message_at = now
    thread.updated_at = now
    session.add(message)
    session.flush()
    return QueueResult(
        message=message,
        duplicate=False,
        suppressed=message.status == CommunicationStatus.CANCELED,
    )


def queue_appointment_notifications(
    session: Session,
    *,
    appointment: Appointment,
    kind: CommunicationKind,
    key_suffix: str,
    actor: str,
) -> AutomationResult:
    result = AutomationResult()
    for channel in CommunicationChannel:
        queued = queue_communication(
            session,
            organization_id=appointment.organization_id,
            client_id=appointment.client_id,
            location_id=appointment.location_id,
            channel=channel,
            kind=kind,
            automation_key=f"appointment:{appointment.id}:{key_suffix}:{channel.value}",
            appointment_id=appointment.id,
        )
        result = result.add(queued)
        if not queued.duplicate:
            record_system_audit_event(
                session,
                organization_id=appointment.organization_id,
                actor=actor,
                action="communication.queue" if not queued.suppressed else "communication.suppress",
                entity_type="communication_message",
                entity_id=queued.message.id,
                detail={
                    "appointment_id": appointment.id,
                    "kind": kind.value,
                    "channel": channel.value,
                    "reason": queued.message.last_error,
                },
            )
    return result


def queue_client_account_alert(
    session: Session,
    *,
    client: Client,
    location_id: str,
    automation_key: str,
    account_update: str,
    actor: str,
) -> AutomationResult:
    result = AutomationResult()
    for channel in CommunicationChannel:
        queued = queue_communication(
            session,
            organization_id=client.organization_id,
            client_id=client.id,
            location_id=location_id,
            channel=channel,
            kind=CommunicationKind.CREDIT_ALERT,
            automation_key=f"{automation_key}:{channel.value}",
            extra_values={"account_update": account_update},
        )
        result = result.add(queued)
        if not queued.duplicate:
            record_system_audit_event(
                session,
                organization_id=client.organization_id,
                actor=actor,
                action="communication.queue" if not queued.suppressed else "communication.suppress",
                entity_type="communication_message",
                entity_id=queued.message.id,
                detail={
                    "client_id": client.id,
                    "kind": CommunicationKind.CREDIT_ALERT.value,
                    "channel": channel.value,
                    "reason": queued.message.last_error,
                },
            )
    return result


def generate_due_automations(
    session: Session,
    principal: Principal,
    *,
    now: datetime | None = None,
) -> AutomationResult:
    current = now or datetime.now(timezone.utc)
    window_start = current + timedelta(hours=22)
    window_end = current + timedelta(hours=26)
    location_filter = (
        () if principal.all_locations else (Appointment.location_id.in_(principal.location_ids),)
    )
    appointments = list(
        session.execute(
            select(Appointment).where(
                Appointment.status == AppointmentStatus.CONFIRMED,
                Appointment.starts_at >= window_start,
                Appointment.starts_at <= window_end,
                *location_filter,
            )
        ).scalars()
    )
    result = AutomationResult()
    for appointment in appointments:
        for channel in CommunicationChannel:
            reminder = queue_communication(
                session,
                organization_id=principal.organization_id,
                client_id=appointment.client_id,
                location_id=appointment.location_id,
                channel=channel,
                kind=CommunicationKind.APPOINTMENT_REMINDER,
                automation_key=f"appointment:{appointment.id}:reminder:24h:{channel.value}",
                appointment_id=appointment.id,
            )
            result = result.add(reminder)
            if not reminder.duplicate:
                record_audit_event(
                    session,
                    principal,
                    action="communication.queue"
                    if not reminder.suppressed
                    else "communication.suppress",
                    entity_type="communication_message",
                    entity_id=reminder.message.id,
                    detail={
                        "appointment_id": appointment.id,
                        "kind": CommunicationKind.APPOINTMENT_REMINDER.value,
                        "channel": channel.value,
                        "reason": reminder.message.last_error,
                    },
                )

        client = session.get(Client, appointment.client_id)
        service = session.get(Service, appointment.service_id)
        if client is None or service is None:
            continue
        eligibility = evaluate_client_eligibility(session, client, service)
        if eligibility.eligible:
            continue
        for channel in CommunicationChannel:
            intake = queue_communication(
                session,
                organization_id=principal.organization_id,
                client_id=appointment.client_id,
                location_id=appointment.location_id,
                channel=channel,
                kind=CommunicationKind.INTAKE_REMINDER,
                automation_key=f"appointment:{appointment.id}:intake:24h:{channel.value}",
                appointment_id=appointment.id,
            )
            result = result.add(intake)
            if not intake.duplicate:
                record_audit_event(
                    session,
                    principal,
                    action="communication.queue"
                    if not intake.suppressed
                    else "communication.suppress",
                    entity_type="communication_message",
                    entity_id=intake.message.id,
                    detail={
                        "appointment_id": appointment.id,
                        "kind": CommunicationKind.INTAKE_REMINDER.value,
                        "channel": channel.value,
                        "reason": intake.message.last_error,
                    },
                )
    session.flush()
    return result


def dispatch_due_messages(
    session: Session,
    principal: Principal,
    *,
    adapter: DeliveryAdapter | None = None,
    now: datetime | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> tuple[int, int]:
    """Send due messages. With ``checkpoint``, each message is committed as sent before the
    provider call, so a later rollback can never cause the provider to be called twice."""
    current = now or datetime.now(timezone.utc)
    delivery_adapter = adapter or LocalDeliveryAdapter()
    thread_filter = (
        ()
        if principal.all_locations
        else (
            CommunicationMessage.thread_id.in_(
                select(CommunicationThread.id).where(
                    CommunicationThread.location_id.in_(principal.location_ids)
                )
            ),
        )
    )
    messages = list(
        session.execute(
            select(CommunicationMessage)
            .where(
                CommunicationMessage.status == CommunicationStatus.QUEUED,
                CommunicationMessage.scheduled_for <= current,
                *thread_filter,
            )
            .with_for_update(skip_locked=True)
        ).scalars()
    )
    sent = 0
    failed = 0
    for queued in messages:
        if checkpoint is None:
            message = queued
        else:
            claimed = session.execute(
                select(CommunicationMessage)
                .where(
                    CommunicationMessage.id == queued.id,
                    CommunicationMessage.status == CommunicationStatus.QUEUED,
                )
                .with_for_update(skip_locked=True)
            ).scalar_one_or_none()
            if claimed is None:
                continue
            message = claimed
        client = session.get(Client, message.client_id)
        if client is None:
            message.status = CommunicationStatus.CANCELED
            message.last_error = "Client is unavailable"
            action = "communication.suppress"
            record_audit_event(
                session,
                principal,
                action=action,
                entity_type="communication_message",
                entity_id=message.id,
                detail={
                    "attempt_count": message.attempt_count,
                    "channel": message.channel.value,
                    "provider_message_id": "",
                    "error": message.last_error,
                },
            )
            continue
        preference = ensure_preference(session, client)
        recipient, suppression_reason = _recipient_and_suppression(
            client,
            preference,
            channel=message.channel,
            marketing=message.marketing,
        )
        if suppression_reason:
            message.status = CommunicationStatus.CANCELED
            message.recipient = recipient
            message.last_error = suppression_reason
            action = "communication.suppress"
            record_audit_event(
                session,
                principal,
                action=action,
                entity_type="communication_message",
                entity_id=message.id,
                detail={
                    "attempt_count": message.attempt_count,
                    "channel": message.channel.value,
                    "provider_message_id": "",
                    "error": message.last_error,
                },
            )
            continue
        message.recipient = recipient
        message.attempt_count += 1
        if checkpoint is not None:
            message.status = CommunicationStatus.SENT
            message.sent_at = current
            message.last_error = "Handed to provider; result not recorded"
            checkpoint()
        try:
            delivery = delivery_adapter.send(message)
        except ValueError as error:
            message.status = CommunicationStatus.FAILED
            message.sent_at = None
            message.last_error = str(error)
            failed += 1
            action = "communication.delivery_failed"
        else:
            message.provider_message_id = delivery.provider_message_id
            message.sent_at = current
            message.status = (
                CommunicationStatus.DELIVERED if delivery.delivered else CommunicationStatus.SENT
            )
            if delivery.delivered:
                message.delivered_at = current
            message.last_error = ""
            sent += 1
            action = "communication.sent"
        record_audit_event(
            session,
            principal,
            action=action,
            entity_type="communication_message",
            entity_id=message.id,
            detail={
                "attempt_count": message.attempt_count,
                "channel": message.channel.value,
                "provider_message_id": message.provider_message_id or "",
                "error": message.last_error,
            },
        )
    session.flush()
    return sent, failed
