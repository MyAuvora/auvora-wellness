"""Outbound delivery adapters and the background outbox worker."""

from __future__ import annotations

import asyncio
import logging
import uuid

import httpx
from sqlalchemy import select

from .briefing_delivery import send_daily_briefings
from .communications import (
    DeliveryAdapter,
    DeliveryResult,
    LocalDeliveryAdapter,
    dispatch_due_messages,
    generate_due_automations,
)
from .config import Settings
from .database import SessionLocal, bind_session_to_organization
from .dependencies import Principal
from .models import CommunicationChannel, CommunicationMessage, Organization, OrganizationRole

logger = logging.getLogger(__name__)

DEMO_PROVIDER_PREFIX = "demo:"


class DemoDeliveryAdapter:
    """Marks messages delivered without contacting a provider, for demo studios."""

    def send(self, message: CommunicationMessage) -> DeliveryResult:
        if not message.recipient.strip():
            raise ValueError("Recipient is unavailable")
        return DeliveryResult(
            provider_message_id=f"{DEMO_PROVIDER_PREFIX}{uuid.uuid4()}", delivered=True
        )


class ResendEmailAdapter:
    def __init__(
        self,
        api_key: str,
        sender: str,
        api_base: str = "https://api.resend.com",
        client: httpx.Client | None = None,
    ) -> None:
        self._api_key = api_key
        self._sender = sender
        self._api_base = api_base.rstrip("/")
        self._client = client or httpx.Client(timeout=10.0)

    def send(self, message: CommunicationMessage) -> DeliveryResult:
        if not message.recipient.strip():
            raise ValueError("Recipient is unavailable")
        try:
            response = self._client.post(
                f"{self._api_base}/emails",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Idempotency-Key": message.id,
                },
                json={
                    "from": self._sender,
                    "to": [message.recipient],
                    "subject": message.subject or "A message from your studio",
                    "text": message.body,
                },
            )
        except httpx.HTTPError as error:
            raise ValueError("Email provider is unreachable") from error
        if response.status_code >= 400:
            raise ValueError(f"Email provider rejected the message ({response.status_code})")
        provider_id = response.json().get("id", "")
        return DeliveryResult(provider_message_id=f"resend:{provider_id}")


def e164(phone: str) -> str:
    digits = "".join(char for char in phone if char.isdigit())
    if phone.strip().startswith("+"):
        return f"+{digits}"
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"
    raise ValueError("Phone number is not a valid mobile number")


class TwilioSmsAdapter:
    def __init__(
        self,
        account_sid: str,
        auth_token: str,
        sender: str,
        api_base: str = "https://api.twilio.com",
        client: httpx.Client | None = None,
    ) -> None:
        self._account_sid = account_sid
        self._auth_token = auth_token
        self._sender = sender
        self._api_base = api_base.rstrip("/")
        self._client = client or httpx.Client(timeout=10.0)

    def send(self, message: CommunicationMessage) -> DeliveryResult:
        if not message.recipient.strip():
            raise ValueError("Recipient is unavailable")
        sender_field = "MessagingServiceSid" if self._sender.startswith("MG") else "From"
        try:
            response = self._client.post(
                f"{self._api_base}/2010-04-01/Accounts/{self._account_sid}/Messages.json",
                auth=(self._account_sid, self._auth_token),
                data={
                    "To": e164(message.recipient),
                    sender_field: self._sender,
                    "Body": message.body,
                },
            )
        except httpx.HTTPError as error:
            raise ValueError("Text message provider is unreachable") from error
        if response.status_code >= 400:
            raise ValueError(f"Text message provider rejected the message ({response.status_code})")
        return DeliveryResult(provider_message_id=f"twilio:{response.json().get('sid', '')}")


class ChannelRouter:
    def __init__(self, *, email: DeliveryAdapter, sms: DeliveryAdapter) -> None:
        self._email = email
        self._sms = sms

    def send(self, message: CommunicationMessage) -> DeliveryResult:
        adapter = self._email if message.channel == CommunicationChannel.EMAIL else self._sms
        return adapter.send(message)


def delivery_adapter_for(settings: Settings) -> DeliveryAdapter:
    mode = settings.communications_delivery_mode
    email_ready = bool(settings.resend_api_key and settings.communications_email_from)
    sms_ready = bool(
        settings.twilio_account_sid and settings.twilio_auth_token and settings.twilio_from_number
    )
    if mode == "live" and (email_ready or sms_ready):
        return ChannelRouter(
            email=ResendEmailAdapter(
                settings.resend_api_key,
                settings.communications_email_from,
                settings.resend_api_base,
            )
            if email_ready
            else DemoDeliveryAdapter(),
            sms=TwilioSmsAdapter(
                settings.twilio_account_sid,
                settings.twilio_auth_token,
                settings.twilio_from_number,
                settings.twilio_api_base,
            )
            if sms_ready
            else DemoDeliveryAdapter(),
        )
    if mode in {"demo", "live"}:
        return DemoDeliveryAdapter()
    return LocalDeliveryAdapter()


def _system_principal(organization: Organization) -> Principal:
    return Principal(
        organization_id=organization.id,
        organization_slug=organization.slug,
        user_id=None,
        clerk_user_id="system:outbox",
        role=OrganizationRole.OWNER,
        location_ids=(),
        all_locations=True,
        development=False,
    )


def run_outbox_once(settings: Settings) -> tuple[int, int]:
    """Generate due automations and dispatch due messages for every active studio."""
    with SessionLocal() as session:
        organizations = list(
            session.execute(select(Organization).where(Organization.active.is_(True))).scalars()
        )
        session.expunge_all()
    adapter = delivery_adapter_for(settings)
    sent_total = 0
    failed_total = 0
    for organization in organizations:
        session = SessionLocal()
        try:
            bind_session_to_organization(session, organization.id)
            principal = _system_principal(organization)
            generate_due_automations(session, principal)
            sent, failed = dispatch_due_messages(
                session, principal, adapter=adapter, checkpoint=session.commit
            )
            session.commit()
            if settings.communications_delivery_mode == "live":
                send_daily_briefings(session, organization, settings)
            sent_total += sent
            failed_total += failed
        except Exception:
            session.rollback()
            logger.exception("Outbox run failed for organization %s", organization.id)
        finally:
            session.close()
    return sent_total, failed_total


async def outbox_worker(settings: Settings) -> None:
    interval = settings.communications_dispatch_interval_seconds
    while True:
        await asyncio.to_thread(run_outbox_once, settings)
        await asyncio.sleep(interval)
