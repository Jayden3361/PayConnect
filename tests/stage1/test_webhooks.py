"""Signed mock callbacks exercise the same inbox and state changes as Stripe test mode."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from sqlalchemy import func, select

from stage1.signatures import sign_payload
from stage1.webhooks import InboxEvent, MAX_ATTEMPTS

SECRET = "whsec_fixture_only_for_payconnect_tests"


def pending_payment(client, headers):
    response = client.post("/payments", headers={**headers, "Idempotency-Key": uuid4().hex},
                           json={"amount_minor": 1250, "currency": "GBP", "mock_outcome": "processing"})
    assert response.status_code == 201, response.text
    return response.json()


def event(payment, event_type="payment_intent.succeeded", *, created=100, **updates):
    refund = event_type.startswith("refund.")
    obj = {"object": "refund" if refund else "payment_intent",
           "id": "mock_re_" + payment["id"] if refund else payment["provider_id"],
           "amount": 1250, "currency": "gbp", "metadata": {"payconnect_payment": payment["id"]}}
    if refund:
        obj.update(payment_intent=payment["provider_id"], status="succeeded")
    if event_type == "payment_intent.succeeded":
        obj["amount_received"] = 1250
    obj.update(updates)
    return {"id": "evt_" + uuid4().hex, "object": "event", "livemode": False, "type": event_type,
            "created": created, "data": {"object": obj}}


def deliver(client, payload, *, provider="mock", secret=SECRET, timestamp=None, change_bytes=False):
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = sign_payload(raw, secret, timestamp=timestamp)
    return client.post("/webhooks/" + provider, content=raw + (b" " if change_bytes else b""),
                       headers={"Stripe-Signature": signature, "Content-Type": "application/json"})


def detail(client, headers, payment):
    response = client.get("/payments/" + payment["id"], headers=headers)
    assert response.status_code == 200
    return response.json()


def test_changed_body_old_signature_and_wrong_endpoint_secret_leave_database_unchanged(
        client, session, merchant_a_headers):
    payment = pending_payment(client, merchant_a_headers)
    before = detail(client, merchant_a_headers, payment)
    payload = event(payment)
    assert deliver(client, payload, change_bytes=True).status_code == 400
    assert deliver(client, payload, timestamp=int(time.time()) - 600).status_code == 400
    assert deliver(client, payload, provider="stripe").status_code == 400
    payload["livemode"] = True
    assert deliver(client, payload).status_code == 400
    assert detail(client, merchant_a_headers, payment) == before
    assert session.scalar(select(func.count()).select_from(InboxEvent)) == 0


def test_duplicate_and_distinct_callbacks_only_post_one_capture(client, merchant_a_headers):
    payment = pending_payment(client, merchant_a_headers)
    payload = event(payment)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(lambda _: deliver(client, payload), range(2)))
    assert (a.status_code, b.status_code) == (200, 200), (a.text, b.text)
    assert sorted([a.json()["duplicate"], b.json()["duplicate"]]) == [False, True]
    assert a.json()["attempts"] == b.json()["attempts"] == 1

    # A second Stripe event can describe the same payment outcome with a different ID.
    assert deliver(client, event(payment)).json()["status"] == "processed"
    late_failure = event(payment, "payment_intent.payment_failed", created=99)
    assert deliver(client, late_failure).json()["last_error"] == "stale_event"
    payload["data"]["object"]["amount"] += 1
    assert deliver(client, payload).status_code == 409
    payment_detail = detail(client, merchant_a_headers, payment)
    assert payment_detail["status"] == "succeeded"
    assert [(entry["kind"], entry["amount_minor"]) for entry in payment_detail["ledger_entries"]] == [("capture", 1250)]


def test_early_refund_retries_only_for_owner_after_capture(client, merchant_a_headers, merchant_b_headers):
    payment = pending_payment(client, merchant_a_headers)
    refund = event(payment, "refund.updated")
    waiting = deliver(client, refund)
    assert waiting.status_code == 503
    assert waiting.json()["last_error"] == "awaiting_capture"
    path = "/webhooks/inbox/" + refund["id"] + "/retry"
    assert client.get("/webhooks/inbox").status_code in (401, 403)
    assert client.get("/webhooks/inbox?status=failed", headers=merchant_b_headers).json() == []
    assert client.post(path, headers=merchant_b_headers).status_code == 404
    assert [e["event_id"] for e in client.get("/webhooks/inbox?status=failed", headers=merchant_a_headers).json()] == [
        refund["id"]]

    assert deliver(client, event(payment)).json()["status"] == "processed"
    retried = client.post(path, headers=merchant_a_headers)
    assert retried.status_code == 200, retried.text
    assert retried.json()["attempts"] == 2
    assert client.post(path, headers=merchant_a_headers).status_code == 409
    assert deliver(client, refund).json()["duplicate"]
    payment_detail = detail(client, merchant_a_headers, payment)
    assert payment_detail["status"] == "refunded"
    assert [(entry["kind"], entry["amount_minor"]) for entry in payment_detail["ledger_entries"]] == [
        ("capture", 1250), ("refund", -1250)]


def test_merchant_metadata_amount_and_retry_budget(client, merchant_a_headers, merchant_b_headers):
    a = pending_payment(client, merchant_a_headers)
    b = pending_payment(client, merchant_b_headers)
    forged_link = event(a, metadata={"payconnect_payment": b["id"]})
    assert deliver(client, forged_link).json()["last_error"] == "payment_reference_mismatch"
    assert deliver(client, event(a, amount_received=500)).json()["last_error"] == "amount_or_currency_mismatch"
    assert detail(client, merchant_a_headers, a)["status"] == detail(client, merchant_b_headers, b)["status"] == "processing"

    refund = event(a, "refund.created")
    for _ in range(MAX_ATTEMPTS):
        response = deliver(client, refund)
    assert response.json()["status"] == "failed"
    assert response.json()["attempts"] == MAX_ATTEMPTS
    assert client.post(f"/webhooks/inbox/{refund['id']}/retry", headers=merchant_a_headers).status_code == 409
    assert deliver(client, refund).json()["attempts"] == MAX_ATTEMPTS


def test_failed_payment_can_recover_with_a_newer_verified_success(client, merchant_a_headers):
    payment = pending_payment(client, merchant_a_headers)
    assert deliver(client, event(payment, "payment_intent.payment_failed")).json()["status"] == "processed"
    after_decline = detail(client, merchant_a_headers, payment)
    assert after_decline["status"] == "failed"
    assert after_decline["ledger_entries"] == []
    assert deliver(client, event(payment, created=101)).json()["status"] == "processed"
    assert detail(client, merchant_a_headers, payment)["status"] == "succeeded"


def test_charge_summary_and_pending_refund_do_not_post_money(client, merchant_a_headers):
    payment = pending_payment(client, merchant_a_headers)
    assert deliver(client, event(payment)).json()["status"] == "processed"
    charge = event(payment, "charge.refunded", object="charge", id="ch_demo",
                   payment_intent=payment["provider_id"], amount_refunded=1250)
    assert deliver(client, charge).json()["last_error"] == "await_refund_object"
    pending = event(payment, "refund.created", status="pending")
    assert deliver(client, pending).json()["status"] == "processed"
    details = detail(client, merchant_a_headers, payment)
    assert details["status"] == "succeeded" and details["refund_status"] == "processing"
    failed = event(payment, "refund.failed", created=101, status="failed")
    assert deliver(client, failed).json()["status"] == "processed"
    details = detail(client, merchant_a_headers, payment)
    assert details["refund_status"] == "failed"
    assert [entry["kind"] for entry in details["ledger_entries"]] == ["capture"]


def test_later_failed_refund_is_visible_to_its_merchant_for_review(client, merchant_a_headers, merchant_b_headers):
    payment = pending_payment(client, merchant_a_headers)
    assert deliver(client, event(payment)).json()["status"] == "processed"
    assert deliver(client, event(payment, "refund.updated", created=101)).json()["status"] == "processed"

    stale = event(payment, "refund.failed", created=99, status="failed")
    assert deliver(client, stale).json()["last_error"] == "stale_event"
    wrong_operation = event(payment, "refund.failed", created=102, status="failed",
                            metadata={"payconnect_operation": "old_operation"})
    assert deliver(client, wrong_operation).json()["last_error"] == "refund_operation_mismatch"
    failure = event(payment, "refund.failed", created=102, status="failed")
    review = deliver(client, failure).json()
    assert review["status"] == "needs_review"
    assert review["last_error"] == "posted_refund_reported_failed"
    assert deliver(client, failure).json()["duplicate"] is True
    queue = "/webhooks/inbox?status=needs_review"
    assert client.get(queue, headers=merchant_b_headers).json() == []
    assert [row["event_id"] for row in client.get(queue, headers=merchant_a_headers).json()] == [failure["id"]]
    payment_detail = detail(client, merchant_a_headers, payment)
    assert payment_detail["refund_status"] == "needs_review"
    assert [entry["kind"] for entry in payment_detail["events"]].count("refund.needs_review") == 1
    assert [entry["kind"] for entry in payment_detail["ledger_entries"]] == ["capture", "refund"]


def test_stripe_route_binds_only_a_stripe_payment_signed_for_that_endpoint(client_for, merchant_a_headers):
    from stage1.providers import ProviderResult

    class StripeFixture:
        name = "stripe"

        def create_payment(self, *, payment_id, **request):
            return ProviderResult("pi_" + payment_id, "processing", request["amount_minor"], request["currency"])

    with client_for(StripeFixture()) as client:
        payment = pending_payment(client, merchant_a_headers)
        payload = event(payment)
        assert deliver(client, payload).status_code == 503  # A mock signature cannot settle Stripe money.
        assert detail(client, merchant_a_headers, payment)["status"] == "processing"
        success = deliver(client, payload, provider="stripe", secret="whsec_other_fixture_for_stripe")
        assert success.status_code == 200, success.text
        assert success.json()["status"] == "processed"
        assert detail(client, merchant_a_headers, payment)["status"] == "succeeded"
