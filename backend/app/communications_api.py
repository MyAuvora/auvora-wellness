"""Staff inbox, communication preferences, templates, and outbox endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.exc import NoResultFound

from .audit import record_audit_event
from .authorization import Permission
from .communications import (
    dispatch_due_messages,
    ensure_preference,
    generate_due_automations,
    queue_communication,
)
from .config import get_settings
from .database import TenantSession
from .delivery import delivery_adapter_for
from .dependencies import Principal, get_db, require_location_access, require_permission
from .models import (
    Appointment,
    Client,
    ClientCommunicationPreference,
    CommunicationKind,
    CommunicationMessage,
    CommunicationStatus,
    CommunicationTemplate,
    CommunicationThread,
    generate_id,
)
from .schemas import (
    CommunicationAutomationResponse,
    CommunicationDispatchResponse,
    CommunicationMessageResponse,
    CommunicationPreferenceResponse,
    CommunicationPreferenceUpdate,
    CommunicationTemplateCreate,
    CommunicationTemplateResponse,
    CommunicationTemplateUpdate,
    CommunicationThreadResponse,
    CommunicationThreadSummary,
    CommunicationThreadUpdate,
    ManualCommunicationCreate,
)

router = APIRouter(prefix="/api/v1/communications", tags=["communications"])


def _get_client(database: TenantSession, client_id: str) -> Client:
    client = database.get(Client, client_id)
    if client is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Client not found")
    return client


def _get_thread(
    database: TenantSession,
    principal: Principal,
    thread_id: str,
) -> CommunicationThread:
    thread = database.get(CommunicationThread, thread_id)
    if thread is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Thread not found")
    require_location_access(principal, thread.location_id)
    return thread


def _preference_response(
    database: TenantSession,
    client: Client,
) -> CommunicationPreferenceResponse:
    preference = ensure_preference(database, client)
    return CommunicationPreferenceResponse.model_validate(preference)


def _thread_summary(
    database: TenantSession,
    thread: CommunicationThread,
) -> CommunicationThreadSummary:
    client = _get_client(database, thread.client_id)
    latest = database.execute(
        select(CommunicationMessage)
        .where(CommunicationMessage.thread_id == thread.id)
        .order_by(CommunicationMessage.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    return CommunicationThreadSummary(
        id=thread.id,
        client_id=client.id,
        client_name=f"{client.first_name} {client.last_name}",
        location_id=thread.location_id,
        subject=thread.subject,
        closed=thread.closed,
        unread_count=thread.unread_count,
        last_message_at=thread.last_message_at,
        last_message_preview=latest.body[:140] if latest is not None else "",
        last_message_status=latest.status if latest is not None else None,
        preference=_preference_response(database, client),
    )


@router.get("/threads", response_model=list[CommunicationThreadSummary])
def list_communication_threads(
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
    location_id: Annotated[str | None, Query()] = None,
    query: Annotated[str, Query(max_length=120)] = "",
) -> list[CommunicationThreadSummary]:
    if location_id is not None:
        require_location_access(principal, location_id)
    location_filter = (
        (CommunicationThread.location_id == location_id,)
        if location_id is not None
        else (
            ()
            if principal.all_locations
            else (CommunicationThread.location_id.in_(principal.location_ids),)
        )
    )
    statement = (
        select(CommunicationThread)
        .join(Client, Client.id == CommunicationThread.client_id)
        .where(*location_filter)
        .order_by(CommunicationThread.last_message_at.desc())
    )
    for term in query.split():
        statement = statement.where(
            or_(
                Client.first_name.ilike(f"%{term}%"),
                Client.last_name.ilike(f"%{term}%"),
                Client.email.ilike(f"%{term}%"),
            )
        )
    threads = list(database.execute(statement).scalars())
    return [_thread_summary(database, thread) for thread in threads]


@router.get("/threads/{thread_id}", response_model=CommunicationThreadResponse)
def get_communication_thread(
    thread_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationThreadResponse:
    thread = _get_thread(database, principal, thread_id)
    summary = _thread_summary(database, thread)
    messages = list(
        database.execute(
            select(CommunicationMessage)
            .where(CommunicationMessage.thread_id == thread.id)
            .order_by(CommunicationMessage.created_at)
        ).scalars()
    )
    return CommunicationThreadResponse(
        **summary.model_dump(),
        messages=[CommunicationMessageResponse.model_validate(message) for message in messages],
    )


@router.patch("/threads/{thread_id}", response_model=CommunicationThreadResponse)
def update_communication_thread(
    thread_id: str,
    request: CommunicationThreadUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_SEND))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationThreadResponse:
    thread = _get_thread(database, principal, thread_id)
    if request.closed is not None:
        thread.closed = request.closed
    if request.mark_read:
        thread.unread_count = 0
    thread.updated_at = datetime.now(timezone.utc)
    record_audit_event(
        database,
        principal,
        action="communication.thread.update",
        entity_type="communication_thread",
        entity_id=thread.id,
        detail={"closed": thread.closed, "mark_read": request.mark_read},
    )
    database.flush()
    return get_communication_thread(thread.id, principal, database)


@router.post(
    "/messages",
    response_model=CommunicationMessageResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_manual_communication(
    request: ManualCommunicationCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_SEND))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationMessage:
    require_location_access(principal, request.location_id)
    client = _get_client(database, request.client_id)
    if request.appointment_id is not None:
        appointment = database.get(Appointment, request.appointment_id)
        if (
            appointment is None
            or appointment.client_id != client.id
            or appointment.location_id != request.location_id
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Appointment does not match the selected client and location",
            )
    try:
        queued = queue_communication(
            database,
            organization_id=principal.organization_id,
            client_id=client.id,
            location_id=request.location_id,
            channel=request.channel,
            kind=CommunicationKind.MANUAL,
            appointment_id=request.appointment_id,
            template_id=request.template_id,
            subject=request.subject,
            body=request.body,
            marketing=request.marketing,
            created_by_user_id=principal.user_id,
        )
    except (IntegrityError, NoResultFound) as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to queue communication",
        ) from error
    record_audit_event(
        database,
        principal,
        action="communication.queue" if not queued.suppressed else "communication.suppress",
        entity_type="communication_message",
        entity_id=queued.message.id,
        detail={
            "client_id": client.id,
            "channel": queued.message.channel.value,
            "reason": queued.message.last_error,
        },
    )
    return queued.message


@router.post(
    "/messages/{message_id}/retry",
    response_model=CommunicationMessageResponse,
)
def retry_communication(
    message_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_SEND))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationMessage:
    message = database.get(CommunicationMessage, message_id)
    if message is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    thread = _get_thread(database, principal, message.thread_id)
    if message.status != CommunicationStatus.FAILED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only failed messages can be retried",
        )
    message.status = CommunicationStatus.QUEUED
    message.scheduled_for = datetime.now(timezone.utc)
    message.last_error = ""
    record_audit_event(
        database,
        principal,
        action="communication.retry",
        entity_type="communication_message",
        entity_id=message.id,
        detail={"thread_id": thread.id, "attempt_count": message.attempt_count},
    )
    database.flush()
    return message


@router.get(
    "/clients/{client_id}/preferences",
    response_model=CommunicationPreferenceResponse,
)
def get_communication_preferences(
    client_id: str,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationPreferenceResponse:
    client = _get_client(database, client_id)
    if client.home_location_id is not None:
        require_location_access(principal, client.home_location_id)
    return _preference_response(database, client)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


@router.put(
    "/clients/{client_id}/preferences",
    response_model=CommunicationPreferenceResponse,
)
def update_communication_preferences(
    client_id: str,
    request: CommunicationPreferenceUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_SEND))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> ClientCommunicationPreference:
    client = _get_client(database, client_id)
    if client.home_location_id is not None:
        require_location_access(principal, client.home_location_id)
    preference = ensure_preference(database, client)
    if request.expected_updated_at is not None and preference.updated_at is not None:
        if _as_utc(preference.updated_at) > _as_utc(request.expected_updated_at):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="These settings changed after you opened them (the client may have "
                "replied STOP or START). Reload and try again.",
            )
    now = datetime.now(timezone.utc)
    if preference.email_enabled and not request.email_enabled:
        preference.email_opted_out_at = now
    elif request.email_enabled:
        preference.email_opted_out_at = None
    if preference.sms_enabled and not request.sms_enabled:
        preference.sms_opted_out_at = now
    elif request.sms_enabled:
        preference.sms_opted_out_at = None
    preference.email_enabled = request.email_enabled
    preference.sms_enabled = request.sms_enabled
    preference.marketing_email_opt_in = request.marketing_email_opt_in and request.email_enabled
    preference.marketing_sms_opt_in = request.marketing_sms_opt_in and request.sms_enabled
    preference.updated_by_user_id = principal.user_id
    preference.updated_at = now
    record_audit_event(
        database,
        principal,
        action="communication.preference.update",
        entity_type="client",
        entity_id=client.id,
        detail={
            "email_enabled": preference.email_enabled,
            "sms_enabled": preference.sms_enabled,
            "marketing_email_opt_in": preference.marketing_email_opt_in,
            "marketing_sms_opt_in": preference.marketing_sms_opt_in,
        },
    )
    database.flush()
    return preference


@router.get("/templates", response_model=list[CommunicationTemplateResponse])
def list_communication_templates(
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_READ))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> list[CommunicationTemplate]:
    location_filter = (
        ()
        if principal.all_locations
        else (
            or_(
                CommunicationTemplate.location_id.is_(None),
                CommunicationTemplate.location_id.in_(principal.location_ids),
            ),
        )
    )
    return list(
        database.execute(
            select(CommunicationTemplate)
            .where(*location_filter)
            .order_by(CommunicationTemplate.name)
        ).scalars()
    )


@router.post(
    "/templates",
    response_model=CommunicationTemplateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_communication_template(
    request: CommunicationTemplateCreate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationTemplate:
    if request.location_id is not None:
        require_location_access(principal, request.location_id)
    template = CommunicationTemplate(
        id=generate_id("comm_template"),
        organization_id=principal.organization_id,
        location_id=request.location_id,
        key=request.key,
        name=request.name,
        channel=request.channel,
        kind=request.kind,
        subject=request.subject,
        body=request.body,
        marketing=request.marketing,
        active=request.active,
    )
    database.add(template)
    try:
        database.flush()
    except IntegrityError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Template key already exists for this channel",
        ) from error
    record_audit_event(
        database,
        principal,
        action="communication.template.create",
        entity_type="communication_template",
        entity_id=template.id,
        detail={"key": template.key, "channel": template.channel.value},
    )
    return template


@router.patch(
    "/templates/{template_id}",
    response_model=CommunicationTemplateResponse,
)
def update_communication_template(
    template_id: str,
    request: CommunicationTemplateUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationTemplate:
    template = database.get(CommunicationTemplate, template_id)
    if template is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Template not found")
    if template.location_id is not None:
        require_location_access(principal, template.location_id)
    if "name" in request.model_fields_set and request.name is not None:
        template.name = request.name
    if "subject" in request.model_fields_set and request.subject is not None:
        template.subject = request.subject
    if "body" in request.model_fields_set and request.body is not None:
        template.body = request.body
    if "marketing" in request.model_fields_set and request.marketing is not None:
        template.marketing = request.marketing
    if "active" in request.model_fields_set and request.active is not None:
        template.active = request.active
    template.updated_at = datetime.now(timezone.utc)
    record_audit_event(
        database,
        principal,
        action="communication.template.update",
        entity_type="communication_template",
        entity_id=template.id,
        detail={"fields": sorted(request.model_fields_set)},
    )
    database.flush()
    return template


@router.post("/automations/run", response_model=CommunicationAutomationResponse)
def run_communication_automations(
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationAutomationResponse:
    result = generate_due_automations(database, principal)
    return CommunicationAutomationResponse(
        queued=result.queued,
        suppressed=result.suppressed,
        duplicates=result.duplicates,
    )


@router.post("/dispatch", response_model=CommunicationDispatchResponse)
def dispatch_communication_outbox(
    principal: Annotated[Principal, Depends(require_permission(Permission.COMMUNICATION_SEND))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> CommunicationDispatchResponse:
    sent, failed = dispatch_due_messages(
        database, principal, adapter=delivery_adapter_for(get_settings())
    )
    return CommunicationDispatchResponse(sent=sent, failed=failed)
