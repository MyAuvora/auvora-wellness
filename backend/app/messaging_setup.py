"""Email/text connection status, owner test sends, and Twilio STOP/START handling."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from .audit import record_audit_event
from .authorization import Permission
from .communications import ensure_preference
from .config import Settings, get_settings
from .database import SessionLocal, TenantSession, bind_session_to_organization
from .delivery import ResendEmailAdapter, TwilioSmsAdapter, _system_principal, e164
from .dependencies import Principal, get_db, require_permission
from .models import Client, CommunicationChannel, CommunicationMessage, Organization

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/settings/messaging", tags=["settings"])
public_router = APIRouter(prefix="/api/v1/public/twilio", tags=["public"])

STOP_WORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "OPTOUT", "REVOKE"}
START_WORDS = {"START", "UNSTOP", "YES", "OPTIN"}


class MessagingStatus(BaseModel):
    email_connected: bool
    sms_connected: bool
    sending_live: bool
    outbox_running: bool
    email_from: str
    sms_from: str
    briefing_hour: int


class MessagingTest(BaseModel):
    channel: Literal["email", "sms"]
    to: str = Field(min_length=3, max_length=320)


class MessagingTestResult(BaseModel):
    sent: bool
    detail: str


def email_ready(settings: Settings) -> bool:
    return bool(settings.resend_api_key and settings.communications_email_from)


def sms_ready(settings: Settings) -> bool:
    return bool(
        settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_from_number
    )


def _masked(number: str) -> str:
    return f"…{number[-4:]}" if len(number) > 4 else number


@router.get("", response_model=MessagingStatus)
def messaging_status(
    _principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_READ))],
) -> MessagingStatus:
    settings = get_settings()
    return MessagingStatus(
        email_connected=email_ready(settings),
        sms_connected=sms_ready(settings),
        sending_live=settings.communications_delivery_mode == "live",
        outbox_running=settings.communications_dispatch_interval_seconds > 0,
        email_from=settings.communications_email_from,
        sms_from=_masked(settings.twilio_from_number),
        briefing_hour=settings.briefing_delivery_hour,
    )


@router.post("/test", response_model=MessagingTestResult)
def send_test_message(
    payload: MessagingTest,
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> MessagingTestResult:
    settings = get_settings()
    body = "This is a test from Auvora. Email and texting are connected."
    message = CommunicationMessage(
        id=f"test_{uuid.uuid4().hex}",
        recipient=payload.to.strip(),
        subject="Auvora test message",
        body=body,
    )
    if payload.channel == "email":
        if not email_ready(settings):
            raise HTTPException(status.HTTP_409_CONFLICT, "Email is not connected yet")
        message.channel = CommunicationChannel.EMAIL
        adapter: ResendEmailAdapter | TwilioSmsAdapter = ResendEmailAdapter(
            settings.resend_api_key, settings.communications_email_from, settings.resend_api_base
        )
    else:
        if not sms_ready(settings):
            raise HTTPException(status.HTTP_409_CONFLICT, "Texting is not connected yet")
        message.channel = CommunicationChannel.SMS
        adapter = TwilioSmsAdapter(
            settings.twilio_account_sid,
            settings.twilio_auth_token,
            settings.twilio_from_number,
            settings.twilio_api_base,
        )
    try:
        adapter.send(message)
    except ValueError as error:
        return MessagingTestResult(sent=False, detail=str(error))
    record_audit_event(
        database,
        principal,
        action="communication.test_sent",
        entity_type="organization",
        entity_id=principal.organization_id,
        detail={"channel": payload.channel},
    )
    database.commit()
    return MessagingTestResult(sent=True, detail=f"Test {payload.channel} sent to {payload.to}")


def twilio_signature(auth_token: str, url: str, params: dict[str, str]) -> str:
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def apply_sms_keyword(phone: str, keyword: str) -> int:
    """Record STOP/START for every client with this phone number, in every studio."""
    word = keyword.strip().upper()
    if word not in STOP_WORDS | START_WORDS:
        return 0
    try:
        number = e164(phone)
    except ValueError:
        return 0
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        organizations = list(
            session.execute(select(Organization).where(Organization.active.is_(True))).scalars()
        )
        session.expunge_all()
    changed = 0
    for organization in organizations:
        with SessionLocal() as session:
            bind_session_to_organization(session, organization.id)
            clients = session.execute(select(Client).where(Client.phone != "")).scalars()
            for client in clients:
                try:
                    if e164(client.phone) != number:
                        continue
                except ValueError:
                    continue
                preference = ensure_preference(session, client)
                if word in STOP_WORDS:
                    preference.sms_enabled = False
                    preference.marketing_sms_opt_in = False
                    preference.sms_opted_out_at = now
                else:
                    preference.sms_enabled = True
                    preference.sms_opted_out_at = None
                preference.updated_by_user_id = None
                preference.updated_at = now
                record_audit_event(
                    session,
                    _system_principal(organization),
                    action="communication.sms_opt_out"
                    if word in STOP_WORDS
                    else "communication.sms_opt_in",
                    entity_type="client",
                    entity_id=client.id,
                    detail={"keyword": word},
                )
                changed += 1
            session.commit()
    return changed


@public_router.post("/inbound")
async def twilio_inbound(request: Request) -> Response:
    settings = get_settings()
    if not sms_ready(settings):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Texting is not connected")
    params = dict(parse_qsl((await request.body()).decode(), keep_blank_values=True))
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    url = settings.twilio_webhook_url or str(request.url.replace(scheme=scheme))
    expected = twilio_signature(settings.twilio_auth_token, url, params)
    if not hmac.compare_digest(expected, request.headers.get("X-Twilio-Signature", "")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Invalid Twilio signature")
    apply_sms_keyword(params.get("From", ""), params.get("Body", ""))
    return Response("<Response/>", media_type="text/xml")
