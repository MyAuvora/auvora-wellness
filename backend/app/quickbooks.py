"""QuickBooks Online: connect a studio's company with Intuit OAuth, then send its paid sales
(as Sales Receipts), refunds (as Refund Receipts) and the clients behind them (as Customers)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .audit import record_audit_event
from .authorization import Permission
from .billing import DEMO_CARD_PAYMENT_PREFIX
from .config import Settings, get_settings
from .database import SessionLocal, TenantSession, bind_session_to_organization
from .dependencies import Principal, get_db, require_permission
from .models import (
    Client,
    Invoice,
    InvoiceItemType,
    InvoiceLine,
    InvoiceStatus,
    Organization,
    Payment,
    PaymentStatus,
    QuickBooksConnection,
    QuickBooksSyncRecord,
    Refund,
    RefundStatus,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/quickbooks", tags=["quickbooks"])

AUTHORIZE_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
REVOKE_URL = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
API_BASES = {
    "sandbox": "https://sandbox-quickbooks.api.intuit.com",
    "production": "https://quickbooks.api.intuit.com",
}
SCOPE = "com.intuit.quickbooks.accounting"
MINOR_VERSION = "75"
STATE_TTL_SECONDS = 600
REFRESH_MARGIN = timedelta(minutes=5)
BATCH_LIMIT = 200
PAID_STATUSES = (InvoiceStatus.PAID, InvoiceStatus.PARTIALLY_REFUNDED, InvoiceStatus.REFUNDED)
ITEM_NAMES = {
    InvoiceItemType.MEMBERSHIP: "Auvora memberships",
    InvoiceItemType.PACKAGE: "Auvora packages",
    InvoiceItemType.PRODUCT: "Auvora products and sessions",
}
TAX_ITEM_NAME = "Auvora sales tax collected"


class QuickBooksError(Exception):
    pass


@dataclass(frozen=True)
class TokenSet:
    access_token: str
    refresh_token: str
    access_expires_at: datetime
    refresh_expires_at: datetime


def configured(settings: Settings) -> bool:
    return bool(
        settings.quickbooks_client_id
        and settings.quickbooks_client_secret
        and settings.quickbooks_token_key
    )


def redirect_uri(settings: Settings) -> str:
    if settings.quickbooks_redirect_uri:
        return settings.quickbooks_redirect_uri
    return f"{settings.cors_origins[0]}/settings" if settings.cors_origins else ""


def _cipher(settings: Settings) -> Fernet:
    return Fernet(settings.quickbooks_token_key.encode())


def encrypt(settings: Settings, value: str) -> str:
    return _cipher(settings).encrypt(value.encode()).decode()


def decrypt(settings: Settings, value: str) -> str:
    try:
        return _cipher(settings).decrypt(value.encode()).decode()
    except InvalidToken as error:
        raise QuickBooksError("Saved QuickBooks sign-in can't be read; reconnect") from error


def _sign(settings: Settings, payload: str) -> str:
    return hmac.new(
        settings.quickbooks_client_secret.encode(), payload.encode(), hashlib.sha256
    ).hexdigest()


def make_state(settings: Settings, organization_id: str, user_key: str) -> str:
    body = json.dumps(
        {
            "org": organization_id,
            "user": user_key,
            "exp": int(time.time()) + STATE_TTL_SECONDS,
            "nonce": secrets.token_urlsafe(12),
        },
        separators=(",", ":"),
    )
    payload = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return f"{payload}.{_sign(settings, payload)}"


def verify_state(settings: Settings, state: str, organization_id: str, user_key: str) -> None:
    payload, _, signature = state.partition(".")
    if not payload or not hmac.compare_digest(signature, _sign(settings, payload)):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "QuickBooks sign-in link is invalid")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if data.get("exp", 0) < time.time():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "QuickBooks sign-in expired; try again")
    if data.get("org") != organization_id or data.get("user") != user_key:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "QuickBooks sign-in was for another user")


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class QuickBooksClient:
    """Thin Intuit OAuth + Accounting API client."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None) -> None:
        self.settings = settings
        self._client = client or httpx.Client(timeout=20.0)

    @property
    def api_base(self) -> str:
        return API_BASES.get(self.settings.quickbooks_environment, API_BASES["sandbox"])

    def authorize_url(self, state: str) -> str:
        query = urlencode(
            {
                "client_id": self.settings.quickbooks_client_id,
                "response_type": "code",
                "scope": SCOPE,
                "redirect_uri": redirect_uri(self.settings),
                "state": state,
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    def _token_request(self, data: dict[str, str]) -> TokenSet:
        try:
            response = self._client.post(
                TOKEN_URL,
                data=data,
                auth=(self.settings.quickbooks_client_id, self.settings.quickbooks_client_secret),
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as error:
            raise QuickBooksError("Couldn't reach Intuit") from error
        if response.status_code != 200:
            raise QuickBooksError("Intuit refused the QuickBooks sign-in; reconnect")
        body = response.json()
        now = datetime.now(timezone.utc)
        return TokenSet(
            access_token=body["access_token"],
            refresh_token=body["refresh_token"],
            access_expires_at=now + timedelta(seconds=int(body.get("expires_in", 3600))),
            refresh_expires_at=now
            + timedelta(seconds=int(body.get("x_refresh_token_expires_in", 8_640_000))),
        )

    def exchange_code(self, code: str) -> TokenSet:
        return self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(self.settings),
            }
        )

    def refresh(self, refresh_token: str) -> TokenSet:
        return self._token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def revoke(self, token: str) -> None:
        try:
            self._client.post(
                REVOKE_URL,
                json={"token": token},
                auth=(self.settings.quickbooks_client_id, self.settings.quickbooks_client_secret),
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError:
            logger.warning("QuickBooks token revoke failed")

    def _request(
        self,
        method: str,
        realm_id: str,
        path: str,
        access_token: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            response = self._client.request(
                method,
                f"{self.api_base}/v3/company/{realm_id}/{path}",
                params={"minorversion": MINOR_VERSION, **(params or {})},
                json=body,
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
        except httpx.HTTPError as error:
            raise QuickBooksError("Couldn't reach QuickBooks") from error
        if response.status_code == 401:
            raise QuickBooksError("QuickBooks sign-in expired; reconnect")
        if response.status_code >= 400:
            raise QuickBooksError(_fault_message(response))
        return response.json()

    def query(self, realm_id: str, access_token: str, statement: str) -> dict[str, Any]:
        body = self._request("GET", realm_id, "query", access_token, params={"query": statement})
        return body.get("QueryResponse", {})

    def create(
        self,
        realm_id: str,
        access_token: str,
        entity: str,
        body: dict[str, Any],
        request_id: str,
    ) -> dict[str, Any]:
        result = self._request(
            "POST",
            realm_id,
            entity.lower(),
            access_token,
            params={"requestid": request_id},
            body=body,
        )
        return result[entity]

    def company_name(self, realm_id: str, access_token: str) -> str:
        body = self._request("GET", realm_id, f"companyinfo/{realm_id}", access_token)
        return str(body.get("CompanyInfo", {}).get("CompanyName", ""))


def _fault_message(response: httpx.Response) -> str:
    try:
        errors = response.json().get("Fault", {}).get("Error", [])
    except ValueError:
        errors = []
    if errors:
        first = errors[0]
        return f"QuickBooks: {first.get('Message', 'error')} {first.get('Detail', '')}".strip()
    return f"QuickBooks returned an error ({response.status_code})"


def get_quickbooks_client() -> QuickBooksClient:
    return QuickBooksClient(get_settings())


class QuickBooksStatus(BaseModel):
    configured: bool
    connected: bool
    environment: str
    company_name: str = ""
    connected_at: datetime | None = None
    sync_from: date | None = None
    last_sync_at: datetime | None = None
    last_error: str = ""
    synced_sales: int = 0
    synced_refunds: int = 0
    synced_customers: int = 0
    auto_sync: bool = False


class QuickBooksConnectStart(BaseModel):
    authorize_url: str


class QuickBooksCallback(BaseModel):
    code: str = Field(min_length=1, max_length=2000)
    state: str = Field(min_length=1, max_length=2000)
    realm_id: str = Field(min_length=1, max_length=64, pattern=r"^\d+$")


class QuickBooksSettingsUpdate(BaseModel):
    sync_from: date


class QuickBooksSyncResult(BaseModel):
    customers: int
    sales_receipts: int
    refund_receipts: int
    remaining: bool
    error: str = ""


def _connection(database: TenantSession) -> QuickBooksConnection | None:
    return database.scalar(select(QuickBooksConnection))


def _studio_zone(database: TenantSession) -> ZoneInfo:
    organization = database.scalar(
        select(Organization).where(Organization.id == database.info.get("organization_id"))
    )
    return ZoneInfo(organization.timezone if organization else "America/New_York")


def build_status(database: TenantSession, settings: Settings) -> QuickBooksStatus:
    connection = _connection(database)
    result = QuickBooksStatus(
        configured=configured(settings),
        connected=connection is not None,
        environment=settings.quickbooks_environment,
        auto_sync=settings.quickbooks_sync_interval_seconds > 0,
    )
    if connection is None:
        return result
    counts: dict[str, int] = {}
    for entity_type in ("customer", "sales_receipt", "refund_receipt"):
        counts[entity_type] = len(
            database.scalars(
                select(QuickBooksSyncRecord.id).where(
                    QuickBooksSyncRecord.realm_id == connection.realm_id,
                    QuickBooksSyncRecord.entity_type == entity_type,
                )
            ).all()
        )
    return result.model_copy(
        update={
            "company_name": connection.company_name,
            "connected_at": connection.connected_at,
            "sync_from": connection.sync_from,
            "last_sync_at": connection.last_sync_at,
            "last_error": connection.last_error,
            "synced_customers": counts["customer"],
            "synced_sales": counts["sales_receipt"],
            "synced_refunds": counts["refund_receipt"],
        }
    )


class Syncer:
    """Sends unsynced records for one studio, oldest first, stopping at the first error."""

    def __init__(
        self,
        database: TenantSession,
        connection: QuickBooksConnection,
        client: QuickBooksClient,
        settings: Settings,
    ) -> None:
        self.database = database
        self.connection = connection
        self.client = client
        self.settings = settings
        self.items: dict[str, str] = {}
        self.result = QuickBooksSyncResult(
            customers=0, sales_receipts=0, refund_receipts=0, remaining=False
        )

    @property
    def realm(self) -> str:
        return self.connection.realm_id

    def access_token(self) -> str:
        now = datetime.now(timezone.utc)
        if _aware(self.connection.access_expires_at) - REFRESH_MARGIN > now:
            return decrypt(self.settings, self.connection.access_token_encrypted)
        if _aware(self.connection.refresh_expires_at) <= now:
            raise QuickBooksError("QuickBooks sign-in expired; reconnect")
        refresh_token = decrypt(self.settings, self.connection.refresh_token_encrypted)
        tokens = self.client.refresh(refresh_token)
        store_tokens(self.settings, self.connection, tokens)
        self.database.flush()
        return tokens.access_token

    def _request_id(self, entity_type: str, local_id: str) -> str:
        raw = f"{self.connection.organization_id}:{self.realm}:{entity_type}:{local_id}"
        return hashlib.sha256(raw.encode()).hexdigest()[:36]

    def _mapped(self, entity_type: str, local_id: str) -> str | None:
        return self.database.scalar(
            select(QuickBooksSyncRecord.quickbooks_id).where(
                QuickBooksSyncRecord.realm_id == self.realm,
                QuickBooksSyncRecord.entity_type == entity_type,
                QuickBooksSyncRecord.local_id == local_id,
            )
        )

    def _remember(self, entity_type: str, local_id: str, quickbooks_id: str) -> None:
        self.database.add(
            QuickBooksSyncRecord(
                id=str(uuid.uuid4()),
                organization_id=self.connection.organization_id,
                realm_id=self.realm,
                entity_type=entity_type,
                local_id=local_id,
                quickbooks_id=quickbooks_id,
            )
        )
        self.database.flush()

    def _income_account(self, token: str) -> str:
        accounts = self.client.query(
            self.realm,
            token,
            "select Id, Name from Account where AccountType = 'Income' and Active = true",
        ).get("Account", [])
        if not accounts:
            raise QuickBooksError("QuickBooks has no income account to record sales in")
        preferred = ("Services", "Sales", "Sales of Product Income")
        for name in preferred:
            for account in accounts:
                if account.get("Name") == name:
                    return str(account["Id"])
        return str(accounts[0]["Id"])

    def _refund_account(self, token: str) -> str:
        for statement in (
            "select Id from Account where AccountType = 'Bank' and Active = true",
            "select Id from Account where Name = 'Undeposited Funds'",
        ):
            accounts = self.client.query(self.realm, token, statement).get("Account", [])
            if accounts:
                return str(accounts[0]["Id"])
        raise QuickBooksError("QuickBooks has no bank account to record refunds from")

    def _item(self, token: str, name: str) -> str:
        if name in self.items:
            return self.items[name]
        mapped = self._mapped("item", name)
        if mapped is None:
            found = self.client.query(
                self.realm, token, f"select Id from Item where Name = '{_quote(name)}'"
            ).get("Item", [])
            if found:
                mapped = str(found[0]["Id"])
            else:
                created = self.client.create(
                    self.realm,
                    token,
                    "Item",
                    {
                        "Name": name,
                        "Type": "Service",
                        "IncomeAccountRef": {"value": self._income_account(token)},
                    },
                    self._request_id("item", name),
                )
                mapped = str(created["Id"])
            self._remember("item", name, mapped)
        self.items[name] = mapped
        return mapped

    def _customer(self, token: str, client_id: str) -> str:
        mapped = self._mapped("customer", client_id)
        if mapped is not None:
            return mapped
        client = self.database.get(Client, client_id)
        if client is None:
            raise QuickBooksError("A sale's client is missing")
        name = f"{client.first_name} {client.last_name}".strip()[:90] or "Client"
        display = f"{name} ({client.id[-6:]})"
        found = self.client.query(
            self.realm, token, f"select Id from Customer where DisplayName = '{_quote(display)}'"
        ).get("Customer", [])
        if found:
            quickbooks_id = str(found[0]["Id"])
        else:
            body: dict[str, Any] = {
                "DisplayName": display,
                "GivenName": client.first_name[:100],
                "FamilyName": client.last_name[:100],
            }
            if client.email and "@" in client.email:
                body["PrimaryEmailAddr"] = {"Address": client.email}
            if client.phone:
                body["PrimaryPhone"] = {"FreeFormNumber": client.phone[:30]}
            created = self.client.create(
                self.realm, token, "Customer", body, self._request_id("customer", client_id)
            )
            quickbooks_id = str(created["Id"])
            self.result.customers += 1
        self._remember("customer", client_id, quickbooks_id)
        return quickbooks_id

    def _local_date(self, value: datetime, zone: ZoneInfo) -> str:
        return _aware(value).astimezone(zone).date().isoformat()

    def _sales_receipt(
        self, token: str, invoice: Invoice, paid_at: datetime, zone: ZoneInfo
    ) -> None:
        lines: list[dict[str, Any]] = []
        for line in self.database.scalars(
            select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id).order_by(InvoiceLine.id)
        ):
            lines.append(
                {
                    "DetailType": "SalesItemLineDetail",
                    "Amount": _dollars(line.line_total_cents),
                    "Description": line.description[:4000],
                    "SalesItemLineDetail": {
                        "ItemRef": {"value": self._item(token, ITEM_NAMES[line.item_type])},
                        "Qty": line.quantity,
                        "UnitPrice": _dollars(line.unit_amount_cents),
                    },
                }
            )
        if invoice.discount_cents:
            lines.append(
                {
                    "DetailType": "DiscountLineDetail",
                    "Amount": _dollars(invoice.discount_cents),
                    "DiscountLineDetail": {"PercentBased": False},
                }
            )
        if invoice.tax_cents:
            lines.append(
                {
                    "DetailType": "SalesItemLineDetail",
                    "Amount": _dollars(invoice.tax_cents),
                    "Description": "Sales tax collected",
                    "SalesItemLineDetail": {
                        "ItemRef": {"value": self._item(token, TAX_ITEM_NAME)},
                        "Qty": 1,
                        "UnitPrice": _dollars(invoice.tax_cents),
                    },
                }
            )
        created = self.client.create(
            self.realm,
            token,
            "SalesReceipt",
            {
                "CustomerRef": {"value": self._customer(token, invoice.client_id)},
                "TxnDate": self._local_date(paid_at, zone),
                "DocNumber": invoice.number[:21],
                "PrivateNote": f"Auvora invoice {invoice.number}",
                "Line": lines,
            },
            self._request_id("sales_receipt", invoice.id),
        )
        self._remember("sales_receipt", invoice.id, str(created["Id"]))
        self.result.sales_receipts += 1

    def _refund_receipt(self, token: str, refund: Refund, invoice: Invoice, zone: ZoneInfo) -> None:
        created = self.client.create(
            self.realm,
            token,
            "RefundReceipt",
            {
                "CustomerRef": {"value": self._customer(token, invoice.client_id)},
                "TxnDate": self._local_date(refund.processed_at or refund.created_at, zone),
                "DocNumber": f"R-{invoice.number}"[:21],
                "PrivateNote": f"Auvora refund for invoice {invoice.number}: {refund.reason}"[
                    :4000
                ],
                "DepositToAccountRef": {"value": self._refund_account(token)},
                "Line": [
                    {
                        "DetailType": "SalesItemLineDetail",
                        "Amount": _dollars(refund.amount_cents),
                        "Description": f"Refund: {refund.reason}"[:4000],
                        "SalesItemLineDetail": {
                            "ItemRef": {
                                "value": self._item(token, ITEM_NAMES[InvoiceItemType.PRODUCT])
                            },
                            "Qty": 1,
                            "UnitPrice": _dollars(refund.amount_cents),
                        },
                    }
                ],
            },
            self._request_id("refund_receipt", refund.id),
        )
        self._remember("refund_receipt", refund.id, str(created["Id"]))
        self.result.refund_receipts += 1

    def run(self) -> QuickBooksSyncResult:
        zone = _studio_zone(self.database)
        since = datetime.combine(self.connection.sync_from, datetime.min.time(), zone)
        synced = select(QuickBooksSyncRecord.local_id).where(
            QuickBooksSyncRecord.realm_id == self.realm
        )
        test_card_invoices = select(Payment.invoice_id).where(
            Payment.provider_payment_id.like(f"{DEMO_CARD_PAYMENT_PREFIX}%")
        )
        paid = (
            select(
                Payment.invoice_id,
                func.max(func.coalesce(Payment.processed_at, Payment.created_at)).label("paid_at"),
            )
            .where(Payment.status == PaymentStatus.SUCCEEDED)
            .group_by(Payment.invoice_id)
            .subquery()
        )
        refunded_at = func.coalesce(Refund.processed_at, Refund.created_at)
        try:
            token = self.access_token()
            invoices = list(
                self.database.execute(
                    select(Invoice, paid.c.paid_at)
                    .join(paid, paid.c.invoice_id == Invoice.id)
                    .where(
                        Invoice.status.in_(PAID_STATUSES),
                        paid.c.paid_at >= since,
                        Invoice.id.not_in(test_card_invoices),
                        Invoice.id.not_in(
                            synced.where(QuickBooksSyncRecord.entity_type == "sales_receipt")
                        ),
                    )
                    .order_by(paid.c.paid_at, Invoice.id)
                    .limit(BATCH_LIMIT + 1)
                ).all()
            )
            for invoice, paid_at in invoices[:BATCH_LIMIT]:
                self._sales_receipt(token, invoice, paid_at, zone)
            budget = BATCH_LIMIT - min(len(invoices), BATCH_LIMIT)
            refunds = list(
                self.database.execute(
                    select(Refund, Invoice)
                    .join(Invoice, Invoice.id == Refund.invoice_id)
                    .where(
                        Refund.status == RefundStatus.SUCCEEDED,
                        refunded_at >= since,
                        Invoice.id.not_in(test_card_invoices),
                        Refund.id.not_in(
                            synced.where(QuickBooksSyncRecord.entity_type == "refund_receipt")
                        ),
                    )
                    .order_by(refunded_at, Refund.id)
                    .limit(budget + 1)
                ).all()
            )
            for refund, invoice in refunds[:budget]:
                self._refund_receipt(token, refund, invoice, zone)
            self.result.remaining = len(invoices) > BATCH_LIMIT or len(refunds) > budget
            self.connection.last_error = ""
        except QuickBooksError as error:
            self.result.error = str(error)
            self.connection.last_error = str(error)[:1000]
        self.connection.last_sync_at = datetime.now(timezone.utc)
        self.database.flush()
        return self.result


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _dollars(cents: int) -> float:
    return round(cents / 100, 2)


def store_tokens(settings: Settings, connection: QuickBooksConnection, tokens: TokenSet) -> None:
    connection.access_token_encrypted = encrypt(settings, tokens.access_token)
    connection.refresh_token_encrypted = encrypt(settings, tokens.refresh_token)
    connection.access_expires_at = tokens.access_expires_at
    connection.refresh_expires_at = tokens.refresh_expires_at


def sync_now(
    database: TenantSession, client: QuickBooksClient, settings: Settings
) -> QuickBooksSyncResult:
    connection = _connection(database)
    if connection is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "QuickBooks isn't connected")
    return Syncer(database, connection, client, settings).run()


def _user_key(principal: Principal) -> str:
    return principal.user_id or principal.clerk_user_id


def _require_configured(settings: Settings) -> None:
    if not configured(settings):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "QuickBooks isn't set up for this CRM yet. Add the Intuit app keys first.",
        )


@router.get("", response_model=QuickBooksStatus)
def quickbooks_status(
    _principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> QuickBooksStatus:
    return build_status(database, get_settings())


@router.post("/connect", response_model=QuickBooksConnectStart)
def start_connect(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    client: Annotated[QuickBooksClient, Depends(get_quickbooks_client)],
) -> QuickBooksConnectStart:
    settings = get_settings()
    _require_configured(settings)
    state = make_state(settings, principal.organization_id, _user_key(principal))
    return QuickBooksConnectStart(authorize_url=client.authorize_url(state))


@router.post("/callback", response_model=QuickBooksStatus)
def finish_connect(
    payload: QuickBooksCallback,
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
    client: Annotated[QuickBooksClient, Depends(get_quickbooks_client)],
) -> QuickBooksStatus:
    settings = get_settings()
    _require_configured(settings)
    verify_state(settings, payload.state, principal.organization_id, _user_key(principal))
    try:
        tokens = client.exchange_code(payload.code)
        company = client.company_name(payload.realm_id, tokens.access_token)
    except QuickBooksError as error:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(error)) from error
    connection = _connection(database)
    today = datetime.now(_studio_zone(database)).date()
    if connection is None:
        connection = QuickBooksConnection(
            id=str(uuid.uuid4()),
            organization_id=principal.organization_id,
            sync_from=today.replace(day=1),
        )
        database.add(connection)
    elif connection.realm_id != payload.realm_id:
        connection.sync_from = today.replace(day=1)
    connection.realm_id = payload.realm_id
    connection.company_name = company[:200]
    connection.connected_by_user_id = principal.user_id
    connection.connected_at = datetime.now(timezone.utc)
    connection.last_error = ""
    store_tokens(settings, connection, tokens)
    database.flush()
    record_audit_event(
        database,
        principal,
        action="quickbooks.connected",
        entity_type="quickbooks_connection",
        entity_id=connection.id,
        detail={"realm_id": payload.realm_id, "company_name": connection.company_name},
    )
    return build_status(database, settings)


@router.put("/settings", response_model=QuickBooksStatus)
def update_quickbooks_settings(
    payload: QuickBooksSettingsUpdate,
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
) -> QuickBooksStatus:
    connection = _connection(database)
    if connection is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "QuickBooks isn't connected")
    if payload.sync_from > datetime.now(_studio_zone(database)).date():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Start date is in the future")
    connection.sync_from = payload.sync_from
    record_audit_event(
        database,
        principal,
        action="quickbooks.sync_from_changed",
        entity_type="quickbooks_connection",
        entity_id=connection.id,
        detail={"sync_from": payload.sync_from.isoformat()},
    )
    return build_status(database, get_settings())


@router.post("/sync", response_model=QuickBooksSyncResult)
def run_sync(
    _principal: Annotated[Principal, Depends(require_permission(Permission.COMMERCE_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
    client: Annotated[QuickBooksClient, Depends(get_quickbooks_client)],
) -> QuickBooksSyncResult:
    settings = get_settings()
    _require_configured(settings)
    return sync_now(database, client, settings)


@router.delete("", status_code=204)
def disconnect(
    principal: Annotated[Principal, Depends(require_permission(Permission.ORGANIZATION_MANAGE))],
    database: Annotated[TenantSession, Depends(get_db)],
    client: Annotated[QuickBooksClient, Depends(get_quickbooks_client)],
) -> None:
    connection = _connection(database)
    if connection is None:
        return
    settings = get_settings()
    if configured(settings):
        try:
            client.revoke(decrypt(settings, connection.refresh_token_encrypted))
        except QuickBooksError:
            pass
    record_audit_event(
        database,
        principal,
        action="quickbooks.disconnected",
        entity_type="quickbooks_connection",
        entity_id=connection.id,
        detail={"realm_id": connection.realm_id},
    )
    database.delete(connection)


def run_quickbooks_sync_once(settings: Settings) -> int:
    """Sync every studio that has QuickBooks connected; returns records sent."""
    with SessionLocal() as session:
        organizations = list(
            session.execute(select(Organization).where(Organization.active.is_(True))).scalars()
        )
        session.expunge_all()
    client = QuickBooksClient(settings)
    sent = 0
    for organization in organizations:
        session = SessionLocal()
        try:
            bind_session_to_organization(session, organization.id)
            connection = session.scalar(select(QuickBooksConnection))
            if connection is None:
                continue
            result = Syncer(session, connection, client, settings).run()
            if result.error:
                logger.warning("QuickBooks sync for %s: %s", organization.id, result.error)
            sent += result.sales_receipts + result.refund_receipts
            session.commit()
        except Exception:
            session.rollback()
            logger.exception("QuickBooks sync failed for organization %s", organization.id)
        finally:
            session.close()
    return sent


async def quickbooks_worker(settings: Settings) -> None:
    while True:
        try:
            await asyncio.to_thread(run_quickbooks_sync_once, settings)
        except Exception:
            logger.exception("QuickBooks sync pass failed")
        await asyncio.sleep(settings.quickbooks_sync_interval_seconds)
