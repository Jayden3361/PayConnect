"""A GET verifies the remote result when the provider accepted a POST but its reply was lost."""
from fastapi import HTTPException

from stage1.providers import MockProvider, ProviderRejected


class LostReplies(MockProvider):
    def __init__(self):
        self.remote_payment = self.remote_refund = None
        self.posts = []

    def create_payment(self, **kwargs):
        self.remote_payment = super().create_payment(**kwargs)
        self.posts.append("create")
        raise HTTPException(502, "Lost charge response")

    def refund_payment(self, **kwargs):
        self.remote_refund = super().refund_payment(**kwargs)
        self.posts.append("refund")
        raise HTTPException(502, "Lost refund response")


def test_recover_remote_charge_and_refund_without_another_provider_post(client_for):
    remote = LostReplies()
    create_headers = {"X-API-Key": "pc_demo_01", "Idempotency-Key": "demo-create"}
    refund_headers = {**create_headers, "Idempotency-Key": "demo-refund"}
    order = {"amount_minor": 2400, "currency": "GBP"}
    with client_for(remote) as client:
        assert client.post("/payments", headers=create_headers, json=order).status_code == 502
        correct = {"provider_id": remote.remote_payment.provider_id}
        foreign = {**create_headers, "X-API-Key": "pc_demo_02"}
        assert client.post("/operations/recover", headers=foreign, json=correct).status_code == 404
        wrong = {"provider_id": correct["provider_id"] + "x"}
        assert client.post("/operations/recover", headers=create_headers, json=wrong).status_code == 409
        captured = client.post("/operations/recover", headers=create_headers, json=correct)
        assert captured.status_code == 200
        assert captured.json()["status"] == "succeeded"
        assert client.post("/payments", headers=create_headers, json=order).json() == captured.json()

        path = "/payments/" + captured.json()["id"]
        assert client.post(path + "/refund", headers=refund_headers).status_code == 502
        correct = {"provider_id": remote.remote_refund.provider_id}
        wrong = {"provider_id": correct["provider_id"][:-4] + "other"}
        assert client.post("/operations/recover", headers=refund_headers, json=wrong).status_code == 409
        recovered = client.post("/operations/recover", headers=refund_headers, json=correct)
        assert recovered.json()["status"] == "refunded"
        assert client.post("/operations/recover", headers=refund_headers, json=correct).json() == recovered.json()
        assert client.post(path + "/refund", headers=refund_headers).json() == recovered.json()
        entries = client.get(path, headers=create_headers).json()["ledger_entries"]
        assert [entry["amount_minor"] for entry in entries] == [2400, -2400]
        assert remote.posts == ["create", "refund"]


def test_definitive_provider_reject_is_a_completed_failed_payment(client_for):
    class Rejected(MockProvider):
        calls = 0

        def create_payment(self, **kwargs):
            self.calls += 1
            raise ProviderRejected()

    remote = Rejected()
    headers = {"X-API-Key": "pc_demo_01", "Idempotency-Key": "demo-create"}
    with client_for(remote) as client:
        order = {"amount_minor": 1, "currency": "GBP"}
        created = client.post("/payments", headers=headers, json=order)
        assert created.status_code == 201
        assert created.json()["status"] == "failed"
        assert client.post("/payments", headers=headers, json=order).json() == created.json()
        detail = client.get("/payments/" + created.json()["id"], headers=headers).json()
        assert detail["ledger_entries"] == []
        assert remote.calls == 1
