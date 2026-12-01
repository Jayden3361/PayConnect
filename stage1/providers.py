"""Stage 1 payment providers. Both adapters use the same four response fields."""
import hashlib
import os
import re
from dataclasses import dataclass
from typing import Literal

import httpx
from fastapi import HTTPException

PaymentState = Literal["succeeded", "processing", "failed"]
STRIPE_API_VERSION = "2026-11-18.endive"
STRIPE_API_ROOT = "https://api.stripe.com/v1"
TEST_METHODS = {
    "succeeded": "pm_card_visa",
    "failed": "pm_card_visa_chargeDeclined",
    "processing": "pm_card_authenticationRequired",
}


@dataclass(frozen=True)
class ProviderResult:
    provider_id: str
    status: PaymentState
    amount_minor: int
    currency: str


def _state(outcome: str) -> str:
    outcome = "processing" if outcome == "pending" else outcome
    if outcome not in TEST_METHODS:
        raise HTTPException(422, "Unknown test payment outcome.")
    return outcome


class ProviderRejected(HTTPException):
    """Stripe explicitly rejected a parameter before creating a money object."""

    def __init__(self):
        super().__init__(422, "Stripe rejected the request parameters. Review amount and currency.")


class MockProvider:
    name = "mock"

    def create_payment(self, *, payment_id: str, amount_minor: int, currency: str,
                       idempotency_key: str, mock_outcome: str = "succeeded") -> ProviderResult:
        status = _state(mock_outcome)
        reference = f"mock_pi_{status}_{currency}_{amount_minor}_{payment_id}"
        return ProviderResult(reference, status, amount_minor, currency)

    def get_payment(self, *, provider_id: str) -> ProviderResult:
        return self._read(provider_id, "pi")

    def refund_payment(self, *, payment_id: str, provider_id: str, amount_minor: int,
                       currency: str, idempotency_key: str) -> ProviderResult:
        original = self.get_payment(provider_id=provider_id)
        if (not provider_id.endswith("_" + payment_id) or original.currency != currency
            or original.amount_minor != amount_minor):
            raise HTTPException(409, "Refund does not match the original payment.")
        # The persisted payment or its verified webhook establishes the final capture status.
        operation = _idempotency_key("refund", payment_id, idempotency_key)
        reference = f"mock_re_succeeded_{currency}_{amount_minor}_{payment_id}.{operation}"
        return ProviderResult(reference, "succeeded", amount_minor, currency)

    def get_refund(self, *, provider_id: str) -> ProviderResult:
        return self._read(provider_id, "re")

    def verify_payment_binding(self, *, provider_id: str, payment_id: str, amount_minor: int,
                               currency: str) -> ProviderResult:
        result = self.get_payment(provider_id=provider_id)
        if (provider_id.split("_", 5)[5] != payment_id or
                (result.amount_minor, result.currency) != (amount_minor, currency)):
            raise HTTPException(409, "Provider payment does not match this local order.")
        return result

    def verify_refund_binding(self, *, provider_id: str, payment_id: str, payment_provider_id: str,
                              amount_minor: int, currency: str, operation_id: str) -> ProviderResult:
        self.verify_payment_binding(provider_id=payment_provider_id, payment_id=payment_id,
                                    amount_minor=amount_minor, currency=currency)
        result = self.get_refund(provider_id=provider_id)
        operation = _idempotency_key("refund", payment_id, operation_id)
        if (provider_id.split("_", 5)[5] != f"{payment_id}.{operation}" or
                (result.amount_minor, result.currency) != (amount_minor, currency)):
            raise HTTPException(409, "Provider refund does not match this local order.")
        return result

    @staticmethod
    def _read(provider_id: str, kind: str) -> ProviderResult:
        fields = provider_id.split("_", 5)
        if (len(fields) != 6 or fields[:2] != ["mock", kind] or fields[2] not in TEST_METHODS
            or not fields[4].isdecimal() or len(fields[4]) > 19 or not fields[5]):
            raise HTTPException(404, "Unknown mock provider reference.")
        return ProviderResult(provider_id, fields[2], int(fields[4]), fields[3])


def _idempotency_key(operation: str, payment_id: str, client_key: str) -> str:
    parts = f"stage1\0{operation}\0{payment_id}\0{client_key}".encode()
    return "pc-" + hashlib.sha256(parts).hexdigest()


def _reference(value: str, prefix: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(prefix + r"_[a-zA-Z0-9_]+", value):
        raise HTTPException(502, "Unexpected provider object identifier.")
    return value


class StripeProvider:
    name = "stripe"

    def __init__(self, secret: str | None, transport: httpx.BaseTransport | None = None):
        if not secret or not secret.startswith("sk_test_") or secret == "sk_test_xxxxx":
            raise HTTPException(503, "Configure a Stripe sandbox secret key for this provider.")
        self._secret = secret
        self._transport = transport

    def _request(self, method: str, path: str, *, key: str | None = None, form: dict | None = None) -> dict:
        headers = {"Stripe-Version": STRIPE_API_VERSION}
        if key:
            headers["Idempotency-Key"] = key
        try:
            with httpx.Client(transport=self._transport, timeout=10, follow_redirects=False) as client:
                response = client.request(method, STRIPE_API_ROOT + path, headers=headers,
                                          auth=(self._secret, ""), data=form)
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, "Stripe did not return a usable reply. Retry with the original key.") from exc
        if not isinstance(payload, dict):
            raise HTTPException(502, "Unexpected Stripe response.")
        if response.status_code == 402 and path == "/payment_intents":
            error = payload.get("error")
            intent = error.get("payment_intent") if isinstance(error, dict) else None
            if isinstance(intent, dict):
                return intent
        if response.status_code == 400 and method == "POST":
            error = payload.get("error")
            invalid_values = {"amount_too_small", "amount_too_large", "parameter_invalid_integer",
                              "parameter_invalid_enum", "parameter_missing"}
            if (isinstance(error, dict) and error.get("type") == "invalid_request_error"
                and error.get("code") in invalid_values and not error.get("payment_intent")):
                raise ProviderRejected()
        if not response.is_success:
            raise HTTPException(502, f"Stripe returned HTTP {response.status_code}. Review the operation before retrying.")
        return payload

    @staticmethod
    def _parse(obj: dict, *, kind: str, expected_id: str | None = None) -> ProviderResult:
        reference = _reference(obj.get("id"), "pi" if kind == "payment_intent" else "re")
        if obj.get("object") != kind or (expected_id and reference != expected_id):
            raise HTTPException(502, "Stripe returned a different object than requested.")
        # Refunds do not have a livemode field. Sandbox credentials scope those API calls.
        if obj.get("livemode") is True or (kind == "payment_intent" and obj.get("livemode") is not False):
            raise HTTPException(502, "Expected a Stripe sandbox object.")
        amount = obj.get("amount")
        currency = obj.get("currency")
        if type(amount) is not int or amount <= 0 or currency not in {"gbp", "usd", "eur"}:
            raise HTTPException(502, "Invalid amount or currency in the Stripe response.")
        if kind == "payment_intent":
            states = {"requires_payment_method": "failed", "canceled": "failed", "succeeded": "succeeded",
                      "processing": "processing", "requires_action": "processing",
                      "requires_confirmation": "processing", "requires_capture": "processing"}
        else:
            states = {"succeeded": "succeeded", "failed": "failed", "canceled": "failed",
                      "pending": "processing", "requires_action": "processing"}
        status = states.get(obj.get("status"))
        if status is None:
            raise HTTPException(502, "Unrecognised Stripe status. Keep the operation open for review.")
        if kind == "payment_intent" and status == "succeeded" and obj.get("amount_received") != amount:
            raise HTTPException(502, "Captured amount differs from the PaymentIntent amount.")
        return ProviderResult(reference, status, amount, currency.upper())

    def create_payment(self, *, payment_id: str, amount_minor: int, currency: str,
                       idempotency_key: str, mock_outcome: str = "succeeded") -> ProviderResult:
        if currency not in {"GBP", "USD", "EUR"} or not 0 < amount_minor < 100_000_000:
            raise HTTPException(422, "Stripe card exercises accept GBP, USD or EUR amounts up to eight digits.")
        form = {"amount": str(amount_minor), "currency": currency.lower(), "payment_method_types[]": "card",
                "payment_method": TEST_METHODS[_state(mock_outcome)], "confirm": "true",
                "metadata[payconnect_payment]": payment_id}
        key = _idempotency_key("charge", payment_id, idempotency_key)
        obj = self._request("POST", "/payment_intents", form=form, key=key)
        result = self._parse(obj, kind="payment_intent")
        if ((obj.get("metadata") or {}).get("payconnect_payment") != payment_id
            or (result.amount_minor, result.currency) != (amount_minor, currency)):
            raise HTTPException(502, "Stripe PaymentIntent does not match the local order.")
        return result

    def get_payment(self, *, provider_id: str) -> ProviderResult:
        obj = self._request("GET", "/payment_intents/" + _reference(provider_id, "pi"))
        return self._parse(obj, kind="payment_intent", expected_id=provider_id)

    def refund_payment(self, *, payment_id: str, provider_id: str, amount_minor: int,
                       currency: str, idempotency_key: str) -> ProviderResult:
        form = {"payment_intent": _reference(provider_id, "pi"), "amount": str(amount_minor),
                "metadata[payconnect_payment]": payment_id, "metadata[payconnect_operation]": idempotency_key}
        key = _idempotency_key("refund", payment_id, idempotency_key)
        obj = self._request("POST", "/refunds", form=form, key=key)
        result = self._parse(obj, kind="refund")
        if (obj.get("payment_intent") != provider_id
            or (obj.get("metadata") or {}).get("payconnect_payment") != payment_id
            or (obj.get("metadata") or {}).get("payconnect_operation") != idempotency_key
            or (result.amount_minor, result.currency) != (amount_minor, currency)):
            raise HTTPException(502, "Stripe refund does not match the original payment.")
        return result

    def get_refund(self, *, provider_id: str) -> ProviderResult:
        obj = self._request("GET", "/refunds/" + _reference(provider_id, "re"))
        return self._parse(obj, kind="refund", expected_id=provider_id)


    def verify_payment_binding(self, *, provider_id: str, payment_id: str, amount_minor: int,
                               currency: str) -> ProviderResult:
        obj = self._request("GET", "/payment_intents/" + _reference(provider_id, "pi"))
        result = self._parse(obj, kind="payment_intent", expected_id=provider_id)
        if ((obj.get("metadata") or {}).get("payconnect_payment") != payment_id or
                (result.amount_minor, result.currency) != (amount_minor, currency)):
            raise HTTPException(409, "Provider payment does not match this local order.")
        return result

    def verify_refund_binding(self, *, provider_id: str, payment_id: str, payment_provider_id: str,
                              amount_minor: int, currency: str, operation_id: str) -> ProviderResult:
        obj = self._request("GET", "/refunds/" + _reference(provider_id, "re"))
        result = self._parse(obj, kind="refund", expected_id=provider_id)
        if ((obj.get("metadata") or {}).get("payconnect_payment") != payment_id or
                obj.get("payment_intent") != payment_provider_id or
                (obj.get("metadata") or {}).get("payconnect_operation") != operation_id or
                (result.amount_minor, result.currency) != (amount_minor, currency)):
            raise HTTPException(409, "Provider refund does not match this local order.")
        return result


def get_provider(name: str | None = None, transport: httpx.BaseTransport | None = None):
    mode = os.getenv("PAYCONNECT_PROVIDER", "mock") if name is None else name
    if mode == "mock":
        return MockProvider()
    if mode == "stripe":
        return StripeProvider(os.getenv("STRIPE_SECRET_KEY"), transport)
    raise HTTPException(503, "PAYCONNECT_PROVIDER must be mock or stripe.")
