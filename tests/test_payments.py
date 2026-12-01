import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.main import create_app


@pytest.fixture
def client():
    database_url = (os.environ.get("TEST_DATABASE_URL") or dotenv_values(".env").get("TEST_DATABASE_URL")
                    or os.environ.get("DATABASE_URL"))
    if not database_url:
        pytest.fail("Set TEST_DATABASE_URL or DATABASE_URL to a PostgreSQL database.")
    url = make_url(database_url)
    if url.get_backend_name() not in {"postgres", "postgresql"}:
        pytest.fail("The integration tests require PostgreSQL.")
    url = url.set(drivername="postgresql+psycopg")

    # Use only a new, private test schema, even when the database contains other tables.
    schema = f"payconnect_test_{uuid4().hex}"
    admin = create_engine(url)
    try:
        with admin.begin() as conn:
            conn.execute(CreateSchema(schema))
        try:
            existing_options = url.query.get("options", "")
            options = f"{existing_options} -csearch_path={schema}".strip()
            scoped_url = url.update_query_dict({"options": options})
            app = create_app(database_url=scoped_url.render_as_string(hide_password=False))
            with TestClient(app) as http:
                yield http
        finally:
            with admin.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
    finally:
        admin.dispose()


def test_create_records_success_and_decline_and_rejects_invalid_amounts(client):
    request = {"amount_minor": 1250, "currency": "GBP"}
    for invalid_amount in (0, -1, 12.5):
        response = client.post("/payments", json={**request, "amount_minor": invalid_amount})
        assert response.status_code == 422
    assert client.post("/payments", json={**request, "currency": "XYZ"}).status_code == 422

    for outcome in ("succeeded", "failed"):
        created = client.post("/payments", json={**request, "mock_outcome": outcome})
        assert created.status_code == 201
        payment = created.json()
        detail = client.get(f"/payments/{payment['id']}").json()
        assert detail["status"] == payment["status"] == outcome
        assert detail["amount_minor"] == 1250
        assert detail["currency"] == "GBP"
        assert detail["currency_exponent"] == 2
        assert [event["event_type"] for event in detail["events"]] == [
            "payment_created", f"payment_{outcome}",
        ]
        entries = [(entry["entry_type"], entry["amount_minor"]) for entry in detail["ledger_entries"]]
        assert entries == ([("capture", 1250)] if outcome == "succeeded" else [])
        if outcome == "failed":
            assert client.post(f"/payments/{payment['id']}/refund").status_code == 409
            assert client.get(f"/payments/{payment['id']}").json() == detail


def test_only_one_refund_is_recorded_when_two_requests_arrive_together(client):
    created = client.post("/payments", json={"amount_minor": 1234567, "currency": "USDC"})
    assert created.status_code == 201
    path = f"/payments/{created.json()['id']}"
    start = Barrier(2)

    def request_refund():
        start.wait(timeout=10)
        return client.post(f"{path}/refund").status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(request_refund) for _ in range(2)]
        assert sorted(future.result() for future in futures) == [200, 409]

    detail = client.get(path).json()
    assert detail["status"] == "refunded"
    assert [event["event_type"] for event in detail["events"]] == [
        "payment_created", "payment_succeeded", "payment_refunded",
    ]
    assert [
        (entry["entry_type"], entry["amount_minor"], entry["currency"], entry["currency_exponent"])
        for entry in detail["ledger_entries"]
    ] == [("capture", 1234567, "USDC", 6), ("refund", -1234567, "USDC", 6)]


def test_read_payment_and_status_and_handle_an_unknown_id(client):
    created = client.post("/payments", json={"amount_minor": 1, "currency": "USDC"})
    assert created.status_code == 201
    payment_id = created.json()["id"]
    detail = client.get(f"/payments/{payment_id}")
    assert detail.status_code == 200
    assert detail.json()["amount_minor"] == 1
    assert detail.json()["currency_exponent"] == 6
    status = client.get(f"/payments/{payment_id}/status")
    assert status.status_code == 200
    assert status.json() == {"id": payment_id, "status": "succeeded"}

    missing = f"/payments/{uuid4()}"
    assert client.get(missing).status_code == 404
    assert client.get(f"{missing}/status").status_code == 404
    assert client.post(f"{missing}/refund").status_code == 404
