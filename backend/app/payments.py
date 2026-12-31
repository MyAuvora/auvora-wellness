"""Stripe API boundary and webhook verification."""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass

import httpx
from pydantic import BaseModel, Field, ValidationError

from .config import Settings, get_settings


class PaymentConfigurationError(RuntimeError):
    pass


class PaymentProviderError(RuntimeError):
    pass


class StripeErrorDetail(BaseModel):
    message: str = "Stripe request failed"


class StripeErrorEnvelope(BaseModel):
    error: StripeErrorDetail


class StripeCustomerResponse(BaseModel):
    id: str


class StripePaymentIntentResponse(BaseModel):
    id: str
    client_secret: str | None = None
    status: str
    amount: int
    amount_received: int = 0
    currency: str


class StripeRefundResponse(BaseModel):
    id: str
    status: str | None = None
    amount: int
    currency: str


class StripeWebhookData(BaseModel):
    object: dict[str, object]


class StripeWebhookEvent(BaseModel):
    id: str
    type: str
    account: str | None = None
    data: StripeWebhookData


class StripePaymentIntentObject(BaseModel):
    id: str
    status: str
    amount: int
    amount_received: int = 0
    currency: str
    metadata: dict[str, str] = Field(default_factory=dict)
    last_payment_error: dict[str, object] | None = None


class StripeRefundObject(BaseModel):
    id: str
    status: str | None = None
    amount: int
    currency: str
    metadata: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class StripePaymentIntent:
    id: str
    client_secret: str | None
    status: str
    amount_cents: int
    amount_received_cents: int
    currency: str


@dataclass(frozen=True)
class StripeRefundResult:
    id: str
    status: str
    amount_cents: int
    currency: str


class StripeAccountResponse(BaseModel):
    id: str
    charges_enabled: bool = False
    details_submitted: bool = False


class StripeAccountLinkResponse(BaseModel):
    url: str


class StripeGateway:
    def __init__(self, settings: Settings) -> None:
        self._secret_key = settings.stripe_secret_key
        self._webhook_secret = settings.stripe_webhook_secret
        self._api_base = settings.stripe_api_base.rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self._secret_key)

    def create_customer(
        self,
        *,
        name: str,
        email: str,
        organization_id: str,
        client_id: str,
        idempotency_key: str,
        stripe_account: str | None = None,
    ) -> str:
        response = self._post(
            "/v1/customers",
            {
                "name": name,
                "email": email,
                "metadata[organization_id]": organization_id,
                "metadata[client_id]": client_id,
            },
            idempotency_key=idempotency_key,
            stripe_account=stripe_account,
        )
        return StripeCustomerResponse.model_validate_json(response.text).id

    def create_payment_intent(
        self,
        *,
        customer_id: str,
        amount_cents: int,
        currency: str,
        organization_id: str,
        invoice_id: str,
        payment_id: str,
        idempotency_key: str,
        stripe_account: str | None = None,
    ) -> StripePaymentIntent:
        response = self._post(
            "/v1/payment_intents",
            {
                "amount": str(amount_cents),
                "currency": currency,
                "customer": customer_id,
                "automatic_payment_methods[enabled]": "true",
                "metadata[organization_id]": organization_id,
                "metadata[invoice_id]": invoice_id,
                "metadata[payment_id]": payment_id,
            },
            idempotency_key=idempotency_key,
            stripe_account=stripe_account,
        )
        intent = StripePaymentIntentResponse.model_validate_json(response.text)
        return StripePaymentIntent(
            intent.id,
            intent.client_secret,
            intent.status,
            intent.amount,
            intent.amount_received,
            intent.currency,
        )

    def retrieve_payment_intent(
        self, payment_intent_id: str, stripe_account: str | None = None
    ) -> StripePaymentIntent:
        response = self._get(
            f"/v1/payment_intents/{payment_intent_id}", stripe_account=stripe_account
        )
        intent = StripePaymentIntentResponse.model_validate_json(response.text)
        return StripePaymentIntent(
            intent.id,
            intent.client_secret,
            intent.status,
            intent.amount,
            intent.amount_received,
            intent.currency,
        )

    def create_refund(
        self,
        *,
        provider_payment_id: str,
        amount_cents: int,
        organization_id: str,
        invoice_id: str,
        refund_id: str,
        idempotency_key: str,
        stripe_account: str | None = None,
    ) -> StripeRefundResult:
        response = self._post(
            "/v1/refunds",
            {
                "payment_intent": provider_payment_id,
                "amount": str(amount_cents),
                "metadata[organization_id]": organization_id,
                "metadata[invoice_id]": invoice_id,
                "metadata[refund_id]": refund_id,
            },
            idempotency_key=idempotency_key,
            stripe_account=stripe_account,
        )
        refund = StripeRefundResponse.model_validate_json(response.text)
        return StripeRefundResult(
            refund.id,
            refund.status or "pending",
            refund.amount,
            refund.currency,
        )

    def create_connected_account(
        self, *, business_name: str, organization_id: str, idempotency_key: str
    ) -> StripeAccountResponse:
        response = self._post(
            "/v1/accounts",
            {
                "type": "standard",
                "business_profile[name]": business_name,
                "metadata[organization_id]": organization_id,
            },
            idempotency_key=idempotency_key,
        )
        return StripeAccountResponse.model_validate_json(response.text)

    def retrieve_account(self, account_id: str) -> StripeAccountResponse:
        response = self._get(f"/v1/accounts/{account_id}")
        return StripeAccountResponse.model_validate_json(response.text)

    def create_account_link(self, *, account_id: str, refresh_url: str, return_url: str) -> str:
        response = self._post(
            "/v1/account_links",
            {
                "account": account_id,
                "refresh_url": refresh_url,
                "return_url": return_url,
                "type": "account_onboarding",
            },
            idempotency_key=f"account_link:{uuid.uuid4()}",
        )
        return StripeAccountLinkResponse.model_validate_json(response.text).url

    def verify_webhook(self, payload: bytes, signature_header: str) -> StripeWebhookEvent:
        if not self._webhook_secret:
            raise PaymentConfigurationError("Stripe webhook secret is not configured")
        timestamp, signatures = _parse_signature_header(signature_header)
        if abs(time.time() - timestamp) > 300:
            raise PaymentProviderError("Stripe webhook timestamp is outside the allowed window")
        signed_payload = f"{timestamp}.".encode() + payload
        expected = hmac.new(
            self._webhook_secret.encode(), signed_payload, hashlib.sha256
        ).hexdigest()
        if not any(hmac.compare_digest(expected, signature) for signature in signatures):
            raise PaymentProviderError("Stripe webhook signature is invalid")
        try:
            return StripeWebhookEvent.model_validate_json(payload)
        except ValidationError as exc:
            raise PaymentProviderError("Stripe webhook payload is invalid") from exc

    def _post(
        self,
        path: str,
        data: dict[str, str],
        *,
        idempotency_key: str,
        stripe_account: str | None = None,
    ) -> httpx.Response:
        headers = {"Idempotency-Key": idempotency_key}
        if stripe_account:
            headers["Stripe-Account"] = stripe_account
        return self._request("POST", path, data=data, headers=headers)

    def _get(self, path: str, *, stripe_account: str | None = None) -> httpx.Response:
        headers = {"Stripe-Account": stripe_account} if stripe_account else None
        return self._request("GET", path, headers=headers)

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        if not self._secret_key:
            raise PaymentConfigurationError("Stripe is not configured")
        request_headers = {"Authorization": f"Bearer {self._secret_key}"}
        request_headers.update(headers or {})
        try:
            response = httpx.request(
                method,
                f"{self._api_base}{path}",
                data=data,
                headers=request_headers,
                timeout=15,
            )
        except httpx.HTTPError as exc:
            raise PaymentProviderError("Stripe could not be reached") from exc
        if response.is_success:
            return response
        try:
            detail = StripeErrorEnvelope.model_validate_json(response.text).error.message
        except ValidationError:
            detail = "Stripe request failed"
        raise PaymentProviderError(detail)


def _parse_signature_header(signature_header: str) -> tuple[int, list[str]]:
    timestamp: int | None = None
    signatures: list[str] = []
    for item in signature_header.split(","):
        key, separator, value = item.strip().partition("=")
        if not separator:
            continue
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError as exc:
                raise PaymentProviderError("Stripe webhook timestamp is invalid") from exc
        elif key == "v1":
            signatures.append(value)
    if timestamp is None or not signatures:
        raise PaymentProviderError("Stripe webhook signature header is invalid")
    return timestamp, signatures


def get_stripe_gateway() -> StripeGateway:
    return StripeGateway(get_settings())
