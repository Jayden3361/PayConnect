"""Exercise the local Stage 1 API and print IDs for the matching SQL exercises."""

import argparse
import ipaddress
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from dotenv import load_dotenv

from stage1.signatures import sign_payload


class LabError(Exception):
    """The API did not produce the outcome this exercise is testing."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def local_origin(value):
    parts = urlsplit(value)
    host = parts.hostname or ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    if (not loopback or parts.scheme not in {"http", "https"} or parts.username
            or parts.password or parts.path not in {"", "/"} or parts.query or parts.fragment):
        raise argparse.ArgumentTypeError("Supply a loopback origin, e.g. http://127.0.0.1:8000")
    return value.rstrip("/")


class LocalAPI:
    def __init__(self, origin):
        self.origin = origin
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(self, method, path, *, expected, headers=None, body=None, raw=None):
        headers = dict(headers or {})
        if body is not None:
            raw = json.dumps(body).encode()
        if raw is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.origin + path, data=raw, headers=headers, method=method)
        try:
            response = self.opener.open(request, timeout=15)
        except HTTPError as error:
            response = error
        except (URLError, TimeoutError) as error:
            raise LabError(f"Could not reach {self.origin}. Is the Stage 1 app running?") from error
        with response:
            status = response.status
            content = response.read()
        if status != expected:
            raise LabError(f"{method} {path} returned HTTP {status}; expected {expected}.")
        try:
            return json.loads(content)
        except ValueError as error:
            raise LabError(f"{method} {path} returned invalid JSON.") from error


def check(condition, message):
    if not condition:
        raise LabError(message)


def run_lab(api, first_key, second_key, webhook_secret, pause=False):
    run_id = uuid4().hex
    idem = "lab-pay-" + run_id
    event_id = "evt_lab_" + run_id
    merchant = {"X-API-Key": first_key}
    create_headers = {**merchant, "Idempotency-Key": idem}
    body = {"amount_minor": 1250, "currency": "GBP", "mock_outcome": "processing"}
    steps = []

    payment = api.request("POST", "/payments", expected=201, headers=create_headers, body=body)
    check(payment["status"] == "processing" and payment["provider"] == "mock",
          "This exercise requires the mock provider and the processing outcome.")
    payment_id = payment["id"]
    path = f"/payments/{payment_id}"
    steps.append(f"201 Create £12.50 payment: {payment_id} (processing)")

    replay = api.request("POST", "/payments", expected=201, headers=create_headers, body=body)
    check(replay == payment, "Replaying the same request changed its result.")
    steps.append("201 Same request, same key: original response returned")

    api.request("POST", "/payments", expected=409, headers=create_headers,
                body={**body, "amount_minor": 1300})
    steps.append("409 Same key, different amount: request rejected")

    before = api.request("GET", path, expected=200, headers=merchant)
    check(before["ledger_entries"] == [], "A processing payment already has a ledger entry.")
    event = {
        "id": event_id, "object": "event", "type": "payment_intent.succeeded",
        "created": int(time.time()), "livemode": False,
        "data": {"object": {
            "id": payment["provider_id"], "object": "payment_intent", "status": "succeeded",
            "amount": 1250, "amount_received": 1250, "currency": "gbp",
            "metadata": {"payconnect_payment": payment_id},
        }},
    }
    raw = json.dumps(event, separators=(",", ":")).encode()
    signed = {"Stripe-Signature": sign_payload(raw, webhook_secret)}
    # A trailing space changes the signed bytes while the JSON remains equivalent.
    api.request("POST", "/webhooks/mock", expected=400, headers=signed, raw=raw + b" ")
    after_invalid = api.request("GET", path, expected=200, headers=merchant)
    check(before == after_invalid, "The invalid signature changed the payment.")
    steps.append("400 Signature over different bytes: payment, events and ledger unchanged")
    if pause:
        print(f"\nIn your SQL shell, set:\n\\set payment_id '{payment_id}'\n"
              f"\\set event_id '{event_id}'")
        input("Invalid signature rejected. Check the inbox and ledger, then press Enter. ")
        signed = {"Stripe-Signature": sign_payload(raw, webhook_secret)}

    ack = api.request("POST", "/webhooks/mock", expected=200, headers=signed, raw=raw)
    check(ack["status"] == "processed" and not ack["duplicate"],
          "The valid event was not processed once.")
    steps.append("200 Valid signed webhook: payment captured")
    duplicate = api.request("POST", "/webhooks/mock", expected=200, headers=signed, raw=raw)
    check(duplicate["duplicate"], "A repeat delivery was not recognised.")
    captured = api.request("GET", path, expected=200, headers=merchant)
    check(captured["status"] == "succeeded" and
          [entry["amount_minor"] for entry in captured["ledger_entries"]] == [1250],
          "Two signed deliveries must result in one £12.50 capture.")
    steps.append("200 Same event delivered twice: one +1250 capture")
    if pause:
        input("Signed event delivered twice. Inspect the capture, then press Enter to refund. ")

    refund_headers = {**merchant, "Idempotency-Key": "lab-refund-" + run_id}
    api.request("POST", path + "/refund", expected=200, headers=refund_headers)
    api.request("POST", path + "/refund", expected=200, headers=refund_headers)
    final = api.request("GET", path, expected=200, headers=merchant)
    entries = final["ledger_entries"]
    amounts = sorted(entry["amount_minor"] for entry in entries)
    check(final["status"] == "refunded" and amounts == [-1250, 1250],
          "A full refund replay should leave one capture and one reversal.")
    steps.append("200 Full refund, then replay: +1250 and -1250, net 0")

    other_merchant = {"X-API-Key": second_key}
    api.request("GET", path, expected=404, headers=other_merchant)
    other = api.request("POST", "/payments", expected=201,
                        headers={**other_merchant, "Idempotency-Key": idem},
                        body={**body, "mock_outcome": "failed"})
    check(other["id"] != payment_id and other["merchant_id"] != payment["merchant_id"],
          "Two merchants sharing a key should create independent payments.")
    steps.append("404 Cross-merchant lookup; 201 second merchant uses the same key independently")

    return {"steps": steps, "payment_id": payment_id, "event_id": event_id,
            "other_payment_id": other["id"], "create_idempotency_key": idem,
            "ledger": [{"kind": entry["kind"], "amount_minor": entry["amount_minor"]}
                       for entry in entries],
            "balance_minor": sum(entry["amount_minor"] for entry in entries)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", type=local_origin, default="http://127.0.0.1:8000")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--json", action="store_true", help="Print the full receipt as JSON.")
    modes.add_argument("--pause", action="store_true",
                       help="Pause twice so you can inspect the database before and after capture.")
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    secret = os.getenv("MOCK_WEBHOOK_SECRET")
    if not secret:
        parser.exit(2, "Set MOCK_WEBHOOK_SECRET to the same local value the server uses.\n")
    try:
        keys = json.loads(os.getenv("PAYCONNECT_MERCHANT_KEYS") or
                          '{"m_01":"pc_demo_01","m_02":"pc_demo_02"}')
        first_key, second_key = keys["m_01"], keys["m_02"]
        if not all(isinstance(value, str) and value for value in (first_key, second_key)):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        parser.exit(2, "PAYCONNECT_MERCHANT_KEYS must include keys for m_01 and m_02.\n")
    try:
        receipt = run_lab(LocalAPI(args.base_url), first_key, second_key, secret, args.pause)
    except LabError as error:
        parser.exit(1, f"Lab stopped: {error}\n")
    if args.json:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
    else:
        print(*receipt["steps"], sep="\n")
        print("\nPaste into psql:")
        for name in ["payment_id", "event_id", "other_payment_id", "create_idempotency_key"]:
            print(f"\\set {name} '{receipt[name]}'")


if __name__ == "__main__":
    sys.exit(main())
