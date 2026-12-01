import hashlib
import hmac
from urllib.parse import parse_qs

from fastapi import HTTPException
import httpx
import pytest

from stage1.providers import MockProvider, STRIPE_API_VERSION, StripeProvider, get_provider
from stage1.signatures import sign_payload, verify_signature


def intent(status="succeeded"):
    return {"object": "payment_intent", "id": "pi_01", "amount": 1250, "amount_received": 1250,
            "currency": "gbp", "status": status, "livemode": False,
            "metadata": {"payconnect_payment": "pay01"}}


def refund():
    # The Stripe Refund object has no livemode field.
    return {"object": "refund", "id": "re_01", "amount": 1250, "currency": "gbp",
            "status": "succeeded", "payment_intent": "pi_01",
            "metadata": {"payconnect_payment": "pay01", "payconnect_operation": "example-order"}}


def charge(provider, **kwargs):
    return provider.create_payment(payment_id="pay01", amount_minor=1250, currency="GBP",
                                   idempotency_key="example-order", **kwargs)


def test_stripe_create_retrieve_refund_and_retry_via_http_transport():
    requests = []

    def handler(request):
        assert request.url.host == "api.stripe.com"
        assert request.headers["Stripe-Version"] == STRIPE_API_VERSION
        assert request.headers["Authorization"].startswith("Basic ")
        requests.append(request)
        route = (request.method, request.url.path)
        if route == ("POST", "/v1/payment_intents"):
            assert parse_qs(request.content.decode()) == {
                "amount": ["1250"], "currency": ["gbp"], "confirm": ["true"],
                "payment_method_types[]": ["card"], "payment_method": ["pm_card_visa"],
                "metadata[payconnect_payment]": ["pay01"]}
            return httpx.Response(200, json=intent())
        if route == ("GET", "/v1/payment_intents/pi_01"):
            return httpx.Response(200, json=intent())
        if route == ("POST", "/v1/refunds"):
            assert parse_qs(request.content.decode()) == {
                "amount": ["1250"], "payment_intent": ["pi_01"], "metadata[payconnect_payment]": ["pay01"],
                "metadata[payconnect_operation]": ["example-order"]}
            return httpx.Response(200, json=refund())
        assert route == ("GET", "/v1/refunds/re_01")
        return httpx.Response(200, json=refund())

    provider = StripeProvider("sk_test_fixture", httpx.MockTransport(handler))
    first = charge(provider)
    assert first == charge(provider)
    assert first == provider.get_payment(provider_id="pi_01")
    refund_args = {"payment_id": "pay01", "provider_id": "pi_01", "amount_minor": 1250,
                   "currency": "GBP", "idempotency_key": "example-order"}
    reversal = provider.refund_payment(**refund_args)
    assert reversal == provider.refund_payment(**refund_args)
    assert reversal == provider.get_refund(provider_id="re_01")
    assert (reversal.status, reversal.amount_minor, reversal.currency) == ("succeeded", 1250, "GBP")
    assert requests[0].headers["Idempotency-Key"] == requests[1].headers["Idempotency-Key"]
    assert requests[3].headers["Idempotency-Key"] == requests[4].headers["Idempotency-Key"]
    assert requests[0].headers["Idempotency-Key"] != requests[3].headers["Idempotency-Key"]


def test_decline_and_additional_authentication_are_distinct():
    def handler(request):
        method = parse_qs(request.content.decode())["payment_method"][0]
        if method == "pm_card_visa_chargeDeclined":
            return httpx.Response(402, json={"error": {"payment_intent": intent("requires_payment_method")}})
        assert method == "pm_card_authenticationRequired"
        return httpx.Response(200, json=intent("requires_action"))

    provider = StripeProvider("sk_test_fixture", httpx.MockTransport(handler))
    assert charge(provider, mock_outcome="failed").status == "failed"
    assert charge(provider, mock_outcome="processing").status == "processing"


@pytest.mark.parametrize("patch", [{"amount_received": 10}, {"livemode": True}, {"currency": "usd"},
                                    {"metadata": {"payconnect_payment": "another"}}])
def test_response_must_match_local_payment(patch):
    response = intent() | patch
    provider = StripeProvider("sk_test_fixture", httpx.MockTransport(lambda _: httpx.Response(200, json=response)))
    with pytest.raises(HTTPException) as exc:
        charge(provider)
    assert exc.value.status_code == 502


def test_timeout_preserves_uncertainty_and_retry_key():
    keys = []
    def handler(request):
        keys.append(request.headers["Idempotency-Key"])
        if len(keys) == 1:
            raise httpx.ReadTimeout("simulated connection loss")
        return httpx.Response(200, json=intent())

    provider = StripeProvider("sk_test_fixture", httpx.MockTransport(handler))
    with pytest.raises(HTTPException) as exc:
        charge(provider)
    assert exc.value.status_code == 502
    assert charge(provider).provider_id == "pi_01"
    assert keys[0] == keys[1]


@pytest.mark.parametrize("secret", [None, "sk_live_fixture", "rk_live_fixture", "sk_test_xxxxx"])
def test_live_missing_and_placeholder_keys_do_not_start(secret):
    with pytest.raises(HTTPException) as exc:
        StripeProvider(secret)
    assert exc.value.status_code == 503


def test_mock_works_without_credentials_and_can_refund_confirmed_delayed_payment(monkeypatch):
    monkeypatch.delenv("PAYCONNECT_PROVIDER", raising=False)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    provider = get_provider()
    assert isinstance(provider, MockProvider)
    pending = charge(provider, mock_outcome="processing")
    assert provider.get_payment(provider_id=pending.provider_id) == pending
    reversal = provider.refund_payment(payment_id="pay01", provider_id=pending.provider_id,
                                      amount_minor=1250, currency="GBP", idempotency_key="refund001")
    assert reversal == provider.get_refund(provider_id=reversal.provider_id)


def test_signature_accepts_rotation_and_rejects_expired_future_or_modified_bytes():
    raw, stamp, secret = b'{"id":"evt_1"}', 1700000000, "fixture-signing-secret"
    expected = hmac.new(secret.encode(), b"1700000000." + raw, hashlib.sha256).hexdigest()
    header = sign_payload(raw, secret, timestamp=stamp)
    assert header == f"t={stamp},v1={expected}"
    assert verify_signature(raw, header + ",v1=older", secret, timestamp=stamp)
    assert verify_signature(raw, "v1=old," + header, secret, timestamp=stamp)
    assert not verify_signature(raw + b" ", header, secret, timestamp=stamp)
    assert not verify_signature(raw, header, secret, timestamp=stamp + 301)
    assert not verify_signature(raw, header, secret, timestamp=stamp - 301)
    assert not verify_signature(raw, header + ",t=1", secret, timestamp=stamp)
    assert not verify_signature(raw, header.replace("v1=", "v0="), secret, timestamp=stamp)


def test_http_payment_signed_receipt_and_refund_share_one_ledger(client_for, merchant_a_headers):
    import json
    import time

    captured = intent()
    reverse = refund()

    def stripe_transport(request):
        fields = parse_qs(request.content.decode())
        if request.url.path == "/v1/payment_intents":
            local_id = fields["metadata[payconnect_payment]"][0]
            captured["metadata"] = {"payconnect_payment": local_id}
            return httpx.Response(200, json=captured | {"status": "processing", "amount_received": 0})
        assert request.url.path == "/v1/refunds"
        reverse["metadata"] = captured["metadata"] | {"payconnect_operation": fields["metadata[payconnect_operation]"][0]}
        return httpx.Response(200, json=reverse)

    provider = StripeProvider("sk_test_fixture", httpx.MockTransport(stripe_transport))
    with client_for(provider) as client:
        create_headers = merchant_a_headers | {"Idempotency-Key": "one-checkout"}
        made = client.post("/payments", headers=create_headers, json={"amount_minor": 1250, "currency": "GBP"})
        assert made.status_code == 201, made.text
        payment = made.json()
        assert payment["status"] == "processing"
        body = json.dumps({"id": "evt_01", "type": "payment_intent.succeeded", "livemode": False,
                           "created": int(time.time()), "data": {"object": captured}}).encode()
        signature = sign_payload(body, client.app.state.stripe_webhook_secret)
        headers = {"Stripe-Signature": signature, "Content-Type": "application/json"}
        for _ in range(2):
            receipt = client.post("/webhooks/stripe", content=body, headers=headers)
            assert receipt.status_code == 200, receipt.text
        payment_path = "/payments/" + payment["id"]
        refunded = client.post(payment_path + "/refund", headers=merchant_a_headers | {"Idempotency-Key": "one-refund"})
        assert refunded.status_code == 200, refunded.text
        detail = client.get(payment_path, headers=merchant_a_headers).json()
        assert detail["status"] == "refunded"
        assert [(entry["kind"], entry["amount_minor"]) for entry in detail["ledger_entries"]] == [
            ("capture", 1250), ("refund", -1250)]


def test_recovery_fetches_remote_objects_and_checks_metadata_and_parent():
    reads = []
    def handler(request):
        reads.append(request.method)
        if request.url.path == "/v1/payment_intents/pi_01":
            return httpx.Response(200, json=intent())
        assert request.url.path == "/v1/refunds/re_01"
        return httpx.Response(200, json=refund())

    provider = StripeProvider("sk_test_fixture", httpx.MockTransport(handler))
    expected = {"payment_id": "pay01", "currency": "GBP", "amount_minor": 1250}
    assert provider.verify_payment_binding(provider_id="pi_01", **expected).status == "succeeded"
    assert provider.verify_refund_binding(provider_id="re_01", payment_provider_id="pi_01", operation_id="example-order",
                                          **expected).status == "succeeded"
    for override in [{"payment_id": "other"}, {"currency": "EUR"}, {"amount_minor": 1}]:
        with pytest.raises(HTTPException) as exc:
            provider.verify_payment_binding(provider_id="pi_01", **(expected | override))
        assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        provider.verify_refund_binding(provider_id="re_01", payment_provider_id="pi_other", operation_id="example-order", **expected)
    assert exc.value.status_code == 409
    with pytest.raises(HTTPException) as exc:
        provider.verify_refund_binding(provider_id="re_01", payment_provider_id="pi_01", operation_id="other", **expected)
    assert exc.value.status_code == 409
    assert set(reads) == {"GET"}


def test_definitive_invalid_amount_is_distinct_from_unknown_stripe_outcome():
    from stage1.providers import ProviderRejected

    payload = {"error": {"type": "invalid_request_error", "code": "amount_too_small"}}
    provider = StripeProvider("sk_test_fixture", httpx.MockTransport(lambda _: httpx.Response(400, json=payload)))
    with pytest.raises(ProviderRejected):
        charge(provider)
    provider = StripeProvider("sk_test_fixture", httpx.MockTransport(lambda _: httpx.Response(500, json=payload)))
    with pytest.raises(HTTPException) as error:
        charge(provider)
    assert error.value.status_code == 502
