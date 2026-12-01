"""Verify incoming provider events and apply them once to the merchant's payment."""
import hashlib
import json
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import JSON, BigInteger, DateTime, Index, Integer, String, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import apply_refund_status, apply_status
from .db import Base, Merchant, Payment, get_session, require_merchant
from .signatures import verify_signature


router = APIRouter(prefix="/webhooks", tags=["webhooks"])
SessionDep = Annotated[Session, Depends(get_session)]
MerchantDep = Annotated[Merchant, Depends(require_merchant)]
ProviderName = Literal["mock", "stripe"]
MAX_ATTEMPTS = 5

PAYMENT_TYPES = {
    "payment_intent.processing": "processing",
    "payment_intent.succeeded": "succeeded",
    "payment_intent.payment_failed": "failed",
    "payment_intent.canceled": "failed",
}
REFUND_TYPES = {"refund.created", "refund.updated", "refund.failed"}


class InboxEvent(Base):
    __tablename__ = "s1_webhook_inbox"
    __table_args__ = (
        Index("ix_s1_webhook_merchant_status", "merchant_id", "status"),
        Index("ix_s1_webhook_payment_clock", "payment_id", "family", "provider_created"),
    )
    provider: Mapped[str] = mapped_column(String(12), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(120))
    family: Mapped[str] = mapped_column(String(12))
    provider_created: Mapped[int] = mapped_column(BigInteger)
    # Pin ownership only after a signed event agrees with an actual local payment.
    merchant_id: Mapped[str | None] = mapped_column(String(80))
    payment_id: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(120))
    fingerprint: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def validate_envelope(raw: bytes):
    try:
        event = json.loads(raw)
        if not isinstance(event, dict) or not isinstance(event.get("data"), dict):
            raise ValueError
        obj = event["data"]["object"]
        event_id, event_type, created = event["id"], event["type"], event["created"]
        if (not isinstance(obj, dict)
                or not isinstance(event_id, str) or not 0 < len(event_id) <= 160
                or not isinstance(event_type, str) or not 0 < len(event_type) <= 120
                or type(created) is not int or not 0 <= created <= 2**63 - 1
                or event.get("livemode") is not False):
            raise ValueError
    except (UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError):
        raise HTTPException(400, "Expected a signed test-mode provider event.") from None
    # Stripe objects can carry names, client secrets and billing data. Retain just replay inputs.
    fields = ("id", "object", "amount", "amount_received", "amount_refunded", "currency",
              "payment_intent", "status", "livemode")
    payload = {k: obj[k] for k in fields if k in obj}
    metadata = obj.get("metadata")
    if isinstance(metadata, dict):
        payload["local_id"] = metadata.get("payconnect_payment")
        payload["operation_id"] = metadata.get("payconnect_operation")
    family = "other"
    if event_type in PAYMENT_TYPES:
        family = "payment"
    elif event_type in REFUND_TYPES or event_type == "charge.refunded":
        family = "refund"
    canonical = json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
    return dict(event_id=event_id, event_type=event_type, provider_created=created,
                family=family, payload=payload, fingerprint=hashlib.sha256(canonical).hexdigest())


def result(row, *, duplicate=False):
    provider_object = row.payload.get("id")
    provider_payment = provider_object if row.family == "payment" else row.payload.get("payment_intent")
    return dict(provider=row.provider, event_id=row.event_id, event_type=row.event_type,
                payment_id=row.payment_id, provider_object_id=provider_object,
                provider_payment_id=provider_payment, status=row.status, attempts=row.attempts,
                last_error=row.last_error, duplicate=duplicate)


def stop(row, status, reason):
    row.status, row.last_error = status, reason


def process(session: Session, row: InboxEvent):
    row.attempts += 1
    row.last_error = None
    data, kind = row.payload, row.event_type
    if row.family == "other":
        return stop(row, "ignored", "unsupported_event")
    object_kind = "payment_intent" if row.family == "payment" else "refund"
    if kind == "charge.refunded":
        object_kind = "charge"
    if (data.get("object") != object_kind or data.get("livemode") is True
            or not isinstance(data.get("id"), str) or not 0 < len(data["id"]) <= 160):
        return stop(row, "ignored", "invalid_object")
    provider_id = data["id"] if row.family == "payment" else data.get("payment_intent")
    if not isinstance(provider_id, str) or not 0 < len(provider_id) <= 160:
        return stop(row, "ignored", "invalid_payment_reference")
    currency, amount = data.get("currency"), data.get("amount")
    if not isinstance(currency, str) or type(amount) is not int:
        return stop(row, "ignored", "invalid_amount_or_currency")
    scoped = select(Payment).where(Payment.provider == row.provider).with_for_update()
    payment = session.scalar(scoped.where(Payment.provider_id == provider_id))
    local_id = data.get("local_id")
    if payment is None:
        # An event can beat the provider response. Metadata may identify the tenant,
        # but it never authorises a payment transition without a matching provider ID.
        if isinstance(local_id, str) and 0 < len(local_id) <= 80:
            candidate = session.scalar(scoped.where(Payment.id == local_id))
            if (candidate is not None and candidate.provider_id is None
                    and candidate.amount_minor == amount and candidate.currency == currency.upper()):
                row.payment_id, row.merchant_id = candidate.id, candidate.merchant_id
        return stop(row, "failed", "payment_reference_not_bound")
    if (local_id is not None and local_id != payment.id) or (row.merchant_id and row.merchant_id != payment.merchant_id):
        return stop(row, "ignored", "payment_reference_mismatch")
    row.payment_id, row.merchant_id = payment.id, payment.merchant_id
    if (payment.currency != currency.upper() or payment.amount_minor != amount
            or (kind == "payment_intent.succeeded" and (type(data.get("amount_received")) is not int
                                                        or data["amount_received"] != amount))):
        return stop(row, "ignored", "amount_or_currency_mismatch")
    if kind == "charge.refunded":
        # The charge is an aggregate and does not prove the status of its refund.
        return stop(row, "ignored", "await_refund_object")
    if row.family == "refund":
        operation_id = data.get("operation_id")
        if operation_id is not None and operation_id != payment.refund_operation_id:
            return stop(row, "ignored", "refund_operation_mismatch")
        if payment.provider_refund_id not in (None, data["id"]):
            return stop(row, "ignored", "refund_reference_mismatch")
    latest = session.scalar(select(func.max(InboxEvent.provider_created)).where(
        InboxEvent.payment_id == payment.id, InboxEvent.provider == row.provider,
        InboxEvent.family == row.family, InboxEvent.status == "processed"))
    if latest is not None and row.provider_created < latest:
        return stop(row, "ignored", "stale_event")

    if row.family == "payment":
        state = PAYMENT_TYPES[kind]
        if payment.status in ("succeeded", "refunded") and state != "succeeded":
            return stop(row, "ignored", "terminal_payment")
        apply_status(session, payment, state, source="webhook")
    else:
        refund_status = data.get("status")
        state = {"succeeded": "succeeded", "failed": "failed", "canceled": "failed",
                 "pending": "processing", "requires_action": "processing"}.get(
                     refund_status if isinstance(refund_status, str) else "")
        if state is None:
            return stop(row, "ignored", "unknown_refund_status")
        if payment.status not in ("succeeded", "refunded"):
            return stop(row, "failed", "awaiting_capture")
        if payment.status == "refunded" and state == "failed":
            # A provider may later fail a refund that originally succeeded.
            # Preserve the posted movement and the exact signed exception for review.
            apply_refund_status(session, payment, state, provider_refund_id=data["id"], source="webhook")
            return stop(row, "needs_review", "posted_refund_reported_failed")
        if payment.status == "refunded" and state != "succeeded":
            return stop(row, "ignored", "terminal_refund")
        apply_refund_status(session, payment, state, provider_refund_id=data["id"], source="webhook")
    row.status = "processed"


def respond(row, duplicate):
    # Retryable responses let a provider redeliver an early event after the payment commits.
    code = 503 if row.status == "failed" and row.attempts < MAX_ATTEMPTS else 200
    return JSONResponse(result(row, duplicate=duplicate), status_code=code)


@router.get("/inbox")
def list_events(session: SessionDep, merchant: MerchantDep,
                status: Literal["pending", "processed", "ignored", "failed", "needs_review"] | None = None,
                limit: int = Query(50, ge=1, le=200)):
    query = select(InboxEvent).where(InboxEvent.merchant_id == merchant.id)
    if status:
        query = query.where(InboxEvent.status == status)
    rows = session.scalars(query.order_by(InboxEvent.created_at.desc(), InboxEvent.event_id).limit(limit))
    return [result(row) for row in rows]


@router.post("/inbox/{event_id}/retry")
def retry_event(event_id: str, session: SessionDep, merchant: MerchantDep, provider: ProviderName | None = None):
    query = select(InboxEvent).where(InboxEvent.merchant_id == merchant.id, InboxEvent.event_id == event_id)
    if provider:
        query = query.where(InboxEvent.provider == provider)
    rows = session.scalars(query.with_for_update()).all()
    if not rows:
        raise HTTPException(404, "No event with this ID for this merchant.")
    if len(rows) > 1:
        raise HTTPException(409, "Select the provider for this event ID.")
    row = rows[0]
    if row.status != "failed" or row.attempts >= MAX_ATTEMPTS:
        raise HTTPException(409, "This event is not eligible for retry.")
    process(session, row)
    session.commit()
    return respond(row, True)


async def read_signed_body(request: Request) -> bytes:
    return await request.body()


@router.post("/{provider}")
def receive_event(provider: ProviderName, request: Request, session: SessionDep,
                  raw: Annotated[bytes, Depends(read_signed_body)]):
    secret = getattr(request.app.state, f"{provider}_webhook_secret", None)
    if not secret:
        raise HTTPException(503, f"The {provider} signing secret is not configured.")
    if not verify_signature(raw, request.headers.get("Stripe-Signature", ""), secret):
        raise HTTPException(400, "Invalid webhook signature or timestamp.")
    fields = validate_envelope(raw)
    dialect = session.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    table = InboxEvent.__table__
    inserted = session.execute(insert(table).values(provider=provider, **fields)
                               .on_conflict_do_nothing(index_elements=["provider", "event_id"])
                               .returning(table.c.event_id)).scalar_one_or_none()
    row = session.scalar(select(InboxEvent).where(InboxEvent.provider == provider,
                         InboxEvent.event_id == fields["event_id"]).with_for_update())
    if row.fingerprint != fields["fingerprint"]:
        raise HTTPException(409, "The event ID is already bound to different content.")
    duplicate = inserted is None
    if row.status in {"pending", "failed"} and row.attempts < MAX_ATTEMPTS:
        process(session, row)
    session.commit()
    return respond(row, duplicate)
