"""Exercise the public HTTP contract and independently check the persisted money entries."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import DBAPIError

from stage1.db import LedgerEntry, Payment
from stage1.providers import ProviderResult


ORDER = {"amount_minor": 1250, "currency": "GBP"}


def write_headers(headers, key=None):
    return {**headers, "Idempotency-Key": key or str(uuid4())}


def together(*operations):
    ready = Barrier(len(operations))

    def call(operation):
        ready.wait(timeout=10)
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as workers:
        pending = [workers.submit(call, operation) for operation in operations]
        return [request.result(timeout=30) for request in pending]


def money_rows(session, payment_id):
    return Counter(session.execute(
        select(LedgerEntry.kind, LedgerEntry.amount_minor, LedgerEntry.currency)
        .where(LedgerEntry.payment_id == payment_id)
    ).tuples().all())


def test_idempotent_replay_and_request_conflicts(client, session, merchant_a_headers):
    headers = write_headers(merchant_a_headers)
    original = client.post("/payments", headers=headers, json=ORDER)
    assert original.status_code == 201, original.text
    payment = original.json()
    path = f"/payments/{payment['id']}"
    assert client.post("/payments", headers=headers, json={**ORDER, "amount_minor": 2300}).status_code == 409
    assert client.post(path + "/refund", headers=headers).status_code == 409
    assert client.post("/payments", headers=merchant_a_headers, json=ORDER).status_code == 422
    assert client.post(path + "/refund", headers=merchant_a_headers).status_code == 422
    assert client.post(path + "/refund", headers=write_headers(merchant_a_headers)).status_code == 200

    # Even after the refund, replay must return the original creation response.
    replay = client.post("/payments", headers=headers, json=ORDER)
    assert replay.status_code == original.status_code
    assert replay.json() == payment
    assert session.scalar(select(func.count()).select_from(Payment)) == 1
    assert money_rows(session, payment["id"]) == {("capture", 1250, "GBP"): 1, ("refund", -1250, "GBP"): 1}


def test_concurrent_payment_retries_capture_once(client, session, merchant_a_headers):
    headers = write_headers(merchant_a_headers)

    def create():
        return client.post("/payments", headers=headers, json=ORDER)

    first, second = together(create, create)
    assert [first.status_code, second.status_code] == [201, 201], (first.text, second.text)
    assert first.json() == second.json()
    assert session.scalar(select(func.count()).select_from(Payment)) == 1
    assert money_rows(session, first.json()["id"]) == {("capture", 1250, "GBP"): 1}


def test_decline_is_replayable_without_creating_a_money_entry(client, session, merchant_a_headers):
    headers = write_headers(merchant_a_headers)
    order = {**ORDER, "mock_outcome": "failed"}
    first = client.post("/payments", headers=headers, json=order)
    assert first.status_code == 201 and first.json()["status"] == "failed", first.text
    replay = client.post("/payments", headers=headers, json=order)
    assert replay.status_code == 201 and replay.json() == first.json()
    payment_id = first.json()["id"]
    refusal = client.post(f"/payments/{payment_id}/refund", headers=write_headers(merchant_a_headers))
    assert refusal.status_code == 409
    assert money_rows(session, payment_id) == {}


@pytest.mark.parametrize("same_key,expected", [(True, [200, 200]), (False, [200, 409])])
def test_concurrent_refunds_never_pay_twice(client, session, merchant_a_headers, same_key, expected):
    created = client.post("/payments", headers=write_headers(merchant_a_headers), json=ORDER)
    assert created.status_code == 201, created.text
    payment_id = created.json()["id"]
    path = f"/payments/{payment_id}/refund"
    first_headers = write_headers(merchant_a_headers)
    second_headers = first_headers if same_key else write_headers(merchant_a_headers)
    a, b = together(lambda: client.post(path, headers=first_headers),
                    lambda: client.post(path, headers=second_headers))
    assert sorted([a.status_code, b.status_code]) == expected, (a.text, b.text)
    if same_key:
        assert a.json() == b.json()
    assert client.post(path, headers=write_headers(merchant_a_headers)).status_code == 409
    assert money_rows(session, payment_id) == {("capture", 1250, "GBP"): 1, ("refund", -1250, "GBP"): 1}


def test_merchant_keys_scope_payments_refunds_and_idempotency(client, session, merchant_a_headers, merchant_b_headers):
    shared_key = str(uuid4())
    created = []
    for headers, expected_merchant in ((merchant_a_headers, "m_01"), (merchant_b_headers, "m_02")):
        result = client.post("/payments", headers=write_headers(headers, shared_key), json=ORDER)
        assert result.status_code == 201, result.text
        assert result.json()["merchant_id"] == expected_merchant
        created.append(result.json()["id"])
    assert created[0] != created[1]
    for payment_id, stranger in ((created[0], merchant_b_headers), (created[1], merchant_a_headers)):
        path = f"/payments/{payment_id}"
        assert client.get(path, headers=stranger).status_code == 404
        assert client.get(path + "/status", headers=stranger).status_code == 404
        assert client.post(path + "/refund", headers=write_headers(stranger)).status_code == 404
    assert client.get(f"/payments/{created[0]}").status_code in {401, 403}
    assert client.post("/payments", headers=write_headers({"X-API-Key": "incorrect"}), json=ORDER).status_code in {401, 403}
    for payment_id in created:
        assert money_rows(session, payment_id) == {("capture", 1250, "GBP"): 1}


def test_posted_entries_are_immutable_in_the_database(client, session, merchant_a_headers):
    payment = client.post("/payments", headers=write_headers(merchant_a_headers), json=ORDER)
    assert payment.status_code == 201, payment.text
    payment_id = payment.json()["id"]
    for statement in (update(LedgerEntry).values(amount_minor=999), delete(LedgerEntry)):
        with pytest.raises(DBAPIError, match="append-only"):
            session.execute(statement.where(LedgerEntry.payment_id == payment_id))
        session.rollback()
    assert money_rows(session, payment_id) == {("capture", 1250, "GBP"): 1}


class DelayedProvider:
    """Choose when a remote payment becomes final; allow the first response to be lost."""
    name = "mock"

    def __init__(self):
        self.status = "processing"
        self.remote_creates = {}
        self.attempts = []
        self.lose_first_response = False

    def create_payment(self, *, payment_id, amount_minor, currency, idempotency_key, mock_outcome):
        self.attempts.append((str(payment_id), idempotency_key))
        result = self.remote_creates.setdefault(idempotency_key, ProviderResult(
            f"remote_{payment_id}", self.status, amount_minor, currency))
        if self.lose_first_response and len(self.attempts) == 1:
            raise HTTPException(502, "Simulated lost provider response")
        return result

    def get_payment(self, *, provider_id):
        result = next(item for item in self.remote_creates.values() if item.provider_id == provider_id)
        return ProviderResult(provider_id, self.status, result.amount_minor, result.currency)


@pytest.mark.parametrize("final_state", ["succeeded", "failed"])
def test_delayed_outcome_changes_ledger_only_once(client_for, merchant_a_headers, final_state):
    provider = DelayedProvider()
    with client_for(provider) as http:
        result = http.post("/payments", headers=write_headers(merchant_a_headers), json=ORDER)
        assert result.status_code == 201, result.text
        payment_id = result.json()["id"]
        path = f"/payments/{payment_id}"
        assert result.json()["status"] == "processing"
        assert http.get(path, headers=merchant_a_headers).json()["ledger_entries"] == []
        assert http.post(path + "/refund", headers=write_headers(merchant_a_headers)).status_code == 409

        provider.status = final_state
        for _ in range(2):
            poll = http.get(path + "/status", headers=merchant_a_headers)
            assert poll.status_code == 200, poll.text
            assert poll.json()["status"] == final_state
        with http.app.state.session_factory() as db:
            assert money_rows(db, payment_id) == ({("capture", 1250, "GBP"): 1} if final_state == "succeeded" else {})


def test_retry_after_provider_timeout_keeps_remote_payment_identity(client_for, merchant_a_headers):
    provider = DelayedProvider()
    provider.status = "succeeded"
    provider.lose_first_response = True
    headers = write_headers(merchant_a_headers)
    with client_for(provider) as http:
        assert http.post("/payments", headers=headers, json=ORDER).status_code == 502
        retried = http.post("/payments", headers=headers, json=ORDER)
        assert retried.status_code == 201, retried.text
        assert len(provider.attempts) == 2
        assert provider.attempts[0] == provider.attempts[1]
        with http.app.state.session_factory() as db:
            assert db.scalar(select(func.count()).select_from(Payment)) == 1
            assert money_rows(db, retried.json()["id"]) == {("capture", 1250, "GBP"): 1}


def test_pending_refund_keeps_capture_until_remote_confirmation(client_for, merchant_a_headers):
    class PendingRefund(DelayedProvider):
        refund_state = "processing"

        def refund_payment(self, *, payment_id, provider_id, amount_minor, currency, idempotency_key):
            return ProviderResult("refund_reference", self.refund_state, amount_minor, currency)

        def get_refund(self, *, provider_id):
            return ProviderResult(provider_id, self.refund_state, ORDER["amount_minor"], ORDER["currency"])

    provider = PendingRefund()
    provider.status = "succeeded"
    with client_for(provider) as http:
        created = http.post("/payments", headers=write_headers(merchant_a_headers), json=ORDER)
        assert created.status_code == 201
        payment_id = created.json()["id"]
        path = f"/payments/{payment_id}"
        pending = http.post(path + "/refund", headers=write_headers(merchant_a_headers))
        assert pending.status_code == 200 and pending.json()["refund_status"] == "processing"
        assert http.post(path + "/refund", headers=write_headers(merchant_a_headers)).status_code == 409
        with http.app.state.session_factory() as db:
            assert money_rows(db, payment_id) == {("capture", 1250, "GBP"): 1}
        provider.refund_state = "succeeded"
        for _ in range(2):
            poll = http.get(path + "/status", headers=merchant_a_headers)
            assert poll.status_code == 200 and poll.json()["status"] == "refunded"
        with http.app.state.session_factory() as db:
            assert money_rows(db, payment_id) == {("capture", 1250, "GBP"): 1, ("refund", -1250, "GBP"): 1}
