"""Payment state transitions shared by the API, polling and verified webhooks."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .db import Idempotency, LedgerEntry, Payment, PaymentEvent, new_id
from .providers import ProviderRejected


def payment_for(session: Session, merchant_id: str, payment_id: str, *, lock: bool = False) -> Payment:
    query = select(Payment).where(Payment.merchant_id == merchant_id, Payment.id == payment_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    payment = session.scalar(query)
    if payment is None:
        raise HTTPException(404, "Payment not found.")
    return payment


def _event(session, payment, kind, source):
    session.add(PaymentEvent(payment_id=payment.id, merchant_id=payment.merchant_id, kind=kind, source=source))


def summary(payment: Payment) -> dict:
    return {
        "id": payment.id, "merchant_id": payment.merchant_id, "provider": payment.provider,
        "provider_id": payment.provider_id, "amount_minor": payment.amount_minor,
        "currency": payment.currency, "status": payment.status, "refund_status": payment.refund_status,
    }


def apply_status(session: Session, payment: Payment, new_status: str, source: str = "webhook") -> Payment:
    """Callers commit the movement, timeline and their own receipt in a single transaction."""
    payment = payment_for(session, payment.merchant_id, payment.id, lock=True)
    if new_status not in {"processing", "succeeded", "failed", "refunded"}:
        raise ValueError("Unknown payment status.")
    if new_status == payment.status or payment.status == "refunded" or new_status == "processing":
        return payment
    if new_status == "refunded":
        if payment.status != "succeeded":
            raise HTTPException(409, "Awaiting a successful capture before recording this refund.")
        movement, signed_amount = "refund", -payment.amount_minor
        payment.refund_status = "succeeded"
    elif new_status == "succeeded":
        movement, signed_amount = "capture", payment.amount_minor
    elif payment.status == "succeeded":
        return payment  # An older failure notification cannot undo a posted capture.
    else:
        movement, signed_amount = None, 0
    payment.status = new_status
    if movement:
        session.add(LedgerEntry(payment_id=payment.id, merchant_id=payment.merchant_id,
                                kind=movement, amount_minor=signed_amount, currency=payment.currency))
    _event(session, payment, f"payment.{new_status}", source)
    session.flush()
    return payment


def apply_refund_status(session: Session, payment: Payment, new_status: str,
                        provider_refund_id: str | None = None, source: str = "webhook") -> Payment:
    payment = payment_for(session, payment.merchant_id, payment.id, lock=True)
    if new_status not in {"processing", "succeeded", "failed"}:
        raise ValueError("Unknown refund status.")
    if payment.status == "refunded":
        # The ledger records what was posted. A later confirmed failure needs an
        # explicit reconciliation case, not a second automated refund.
        if (new_status == "failed" and source == "webhook" and provider_refund_id and
                provider_refund_id == payment.provider_refund_id and payment.refund_status != "needs_review"):
            payment.refund_status = "needs_review"
            _event(session, payment, "refund.needs_review", source)
            session.flush()
        return payment
    if payment.status != "succeeded":
        raise HTTPException(409, "Awaiting capture before recording this refund.")
    if provider_refund_id:
        if provider_refund_id in payment.prior_refund_ids:
            return payment  # A notification from an earlier failed refund may arrive during a retry.
        if payment.provider_refund_id not in {None, provider_refund_id}:
            raise HTTPException(409, "Refund reference does not match the active refund.")
        payment.provider_refund_id = provider_refund_id
    if new_status == "succeeded":
        return apply_status(session, payment, "refunded", source)
    if payment.refund_status != new_status and not (payment.refund_status == "failed" and new_status == "processing"):
        payment.refund_status = new_status
        _event(session, payment, f"refund.{new_status}", source)
    session.flush()
    return payment


def _claim(session: Session, merchant_id: str, key: str, action: str, payload: dict) -> Idempotency:
    if not key.strip() or len(key) > 128:
        raise HTTPException(422, "Idempotency-Key must be 1–128 characters.")
    body = json.dumps([action, payload], sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(body.encode()).hexdigest()
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    # The unique constraint arbitrates simultaneous claims; an existing row is then locked for inspection.
    session.execute(insert(Idempotency).values(
        id=new_id(), merchant_id=merchant_id, key=key, operation=action, request_hash=fingerprint, status="processing",
    ).on_conflict_do_nothing(index_elements=["merchant_id", "key"]))
    row = session.scalar(select(Idempotency).where(
        Idempotency.merchant_id == merchant_id, Idempotency.key == key
    ).with_for_update().execution_options(populate_existing=True))
    if row.request_hash != fingerprint:
        raise HTTPException(409, "This Idempotency-Key belongs to a different request.")
    return row


def _operation(session: Session, operation_id: str) -> Idempotency:
    return session.scalar(select(Idempotency).where(Idempotency.id == operation_id)
                          .with_for_update().execution_options(populate_existing=True))


def _check_provider(provider, payment: Payment):
    if provider.name != payment.provider:
        raise HTTPException(409, "This payment belongs to a different provider configuration.")


def _check_retry_window(row: Idempotency, provider) -> None:
    # Stripe may prune its idempotency record after 24h. A blind retry could charge twice.
    since = row.created_at
    if since.tzinfo is None:
        since = since.replace(tzinfo=timezone.utc)
    if provider.name == "stripe" and datetime.now(timezone.utc) - since >= timedelta(hours=24):
        raise HTTPException(409, "This unresolved provider operation needs reconciliation before retrying.")


def _verify_result(result, payment: Payment, expected_id: str | None = None):
    if (result.amount_minor != payment.amount_minor or result.currency != payment.currency or
            not result.provider_id or (expected_id is not None and result.provider_id != expected_id)):
        raise HTTPException(502, "Provider response does not match the payment.")


def _complete(session: Session, row: Idempotency, payment: Payment) -> dict:
    row.status = "completed"
    row.response = summary(payment)
    session.commit()
    return row.response


def _record_rejection(session, operation_id, merchant_id, payment_id):
    row = _operation(session, operation_id)
    if row.response is not None:
        return row.response
    payment = payment_for(session, merchant_id, payment_id, lock=True)
    if row.operation == "create":
        apply_status(session, payment, "failed", "provider")
    elif payment.refund_operation_id == row.id:
        apply_refund_status(session, payment, "failed", source="provider")
    else:
        raise HTTPException(409, "This refund operation has been superseded.")
    return _complete(session, row, payment)


def create_payment(session: Session, merchant_id: str, key: str, payload: dict, provider) -> dict:
    row = _claim(session, merchant_id, key, "create", payload)
    if row.response is not None:
        return row.response
    if row.payment_id is None:
        payment = Payment(id=new_id(), merchant_id=merchant_id, provider=provider.name,
                          amount_minor=payload["amount_minor"], currency=payload["currency"], status="processing")
        session.add(payment)
        session.flush()
        row.payment_id = payment.id
        _event(session, payment, "payment.created", "api")
    else:
        payment = payment_for(session, merchant_id, row.payment_id, lock=True)
    _check_provider(provider, payment)
    _check_retry_window(row, provider)
    # Persist the stable local payment and provider key before crossing the network boundary.
    # A timeout leaves this record recoverable by repeating the original client request.
    session.commit()
    try:
        result = provider.create_payment(payment_id=payment.id, amount_minor=payment.amount_minor,
                                         currency=payment.currency, idempotency_key=row.id,
                                         mock_outcome=payload["mock_outcome"])
    except ProviderRejected:
        # The provider explicitly rejected the request before creating an object.
        # Network errors are ambiguous; those intentionally leave the claim open.
        return _record_rejection(session, row.id, merchant_id, payment.id)
    row = _operation(session, row.id)
    if row.response is not None:
        return row.response
    payment = payment_for(session, merchant_id, row.payment_id, lock=True)
    _verify_result(result, payment, payment.provider_id)
    row.provider_reference = payment.provider_id = result.provider_id
    apply_status(session, payment, result.status, "provider")
    return _complete(session, row, payment)


def refund_payment(session: Session, merchant_id: str, payment_id: str, key: str, provider) -> dict:
    row = _claim(session, merchant_id, key, "full-refund", {"payment_id": payment_id})
    if row.response is not None:
        return row.response
    payment = payment_for(session, merchant_id, payment_id, lock=True)
    _check_provider(provider, payment)
    if row.payment_id is not None and payment.refund_operation_id != row.id:
        raise HTTPException(409, "This refund operation has been superseded. Check the current payment.")
    if payment.refund_operation_id == row.id and payment.status == "refunded":
        return _complete(session, row, payment)  # A webhook finished our own outstanding operation.
    if payment.status != "succeeded" or payment.provider_id is None:
        raise HTTPException(409, "Only a captured, unrefunded payment can be refunded.")
    if payment.refund_operation_id != row.id and payment.refund_status == "processing":
        raise HTTPException(409, "Another refund is already in progress. Retry its original key.")
    _check_retry_window(row, provider)
    if payment.refund_operation_id != row.id:
        payment.refund_operation_id = row.id
        if payment.provider_refund_id:
            payment.prior_refund_ids = [*payment.prior_refund_ids, payment.provider_refund_id]
        payment.provider_refund_id = None
        payment.refund_status = "processing"
        _event(session, payment, "refund.processing", "api")
    row.payment_id = payment.id
    session.commit()
    try:
        result = provider.refund_payment(payment_id=payment.id, provider_id=payment.provider_id,
                                         amount_minor=payment.amount_minor, currency=payment.currency,
                                         idempotency_key=row.id)
    except ProviderRejected:
        return _record_rejection(session, row.id, merchant_id, payment.id)
    row = _operation(session, row.id)
    if row.response is not None:
        return row.response
    payment = payment_for(session, merchant_id, payment_id, lock=True)
    if row.id != payment.refund_operation_id:
        raise HTTPException(409, "This refund operation has been superseded.")
    _verify_result(result, payment, payment.provider_refund_id)
    row.provider_reference = result.provider_id
    apply_refund_status(session, payment, result.status, result.provider_id, "provider")
    return _complete(session, row, payment)


def recover_operation(session: Session, merchant_id: str, key: str, reference: str, provider) -> dict:
    """Recover a lost response without repeating the charge or refund provider POST."""
    row = session.scalar(select(Idempotency).where(
        Idempotency.merchant_id == merchant_id, Idempotency.key == key
    ).with_for_update())
    if row is None or row.payment_id is None:
        raise HTTPException(404, "No such operation for this merchant.")
    if row.response is not None:
        if row.provider_reference != reference:
            raise HTTPException(409, "Recovery reference differs from the completed operation.")
        return row.response
    payment = payment_for(session, merchant_id, row.payment_id, lock=True)
    _check_provider(provider, payment)
    is_refund = row.operation == "full-refund"
    if is_refund and row.id != payment.refund_operation_id:
        raise HTTPException(409, "This refund operation has been superseded.")
    session.commit()
    # A merchant-supplied id is only a lookup hint. Verify it against the provider
    # account, PayConnect metadata, currency and amount before posting anything.
    verification = dict(provider_id=reference, payment_id=payment.id,
                        amount_minor=payment.amount_minor, currency=payment.currency)
    if is_refund:
        result = provider.verify_refund_binding(**verification, payment_provider_id=payment.provider_id,
                                                operation_id=row.id)
    else:
        result = provider.verify_payment_binding(**verification)
    _verify_result(result, payment, reference)
    row = _operation(session, row.id)
    if row.response is not None:
        if row.provider_reference != reference:
            raise HTTPException(409, "Recovery reference differs from the completed operation.")
        return row.response
    payment = payment_for(session, merchant_id, row.payment_id, lock=True)
    if is_refund:
        if row.id != payment.refund_operation_id or payment.provider_refund_id not in (None, reference):
            raise HTTPException(409, "This is not the active refund.")
        apply_refund_status(session, payment, result.status, reference, "recovery")
    else:
        if payment.provider_id not in (None, reference):
            raise HTTPException(409, "Payment is already bound to another provider reference.")
        payment.provider_id = reference
        apply_status(session, payment, result.status, "recovery")
    row.provider_reference = reference
    return _complete(session, row, payment)


def poll(session: Session, payment: Payment, provider) -> dict:
    _check_provider(provider, payment)
    if payment.refund_status == "processing" and payment.provider_refund_id:
        refund, reference = True, payment.provider_refund_id
    elif payment.status == "processing" and payment.provider_id:
        refund, reference = False, payment.provider_id
    else:
        return summary(payment)
    session.commit()  # Poll externally without holding a database lock.
    result = (provider.get_refund if refund else provider.get_payment)(provider_id=reference)
    payment = payment_for(session, payment.merchant_id, payment.id, lock=True)
    _verify_result(result, payment, reference)
    if refund:
        apply_refund_status(session, payment, result.status, reference, "poll")
    else:
        apply_status(session, payment, result.status, "poll")
    session.commit()
    return summary(payment)


def detail(session: Session, payment: Payment) -> dict:
    # All writers lock the payment row. Hold it across these three reads so the
    # status, timeline and ledger represent the same observation under READ COMMITTED.
    payment = payment_for(session, payment.merchant_id, payment.id, lock=True)
    events = session.scalars(select(PaymentEvent).where(PaymentEvent.payment_id == payment.id)
                             .order_by(PaymentEvent.id)).all()
    entries = session.scalars(select(LedgerEntry).where(LedgerEntry.payment_id == payment.id)
                              .order_by(LedgerEntry.id)).all()
    return {
        **summary(payment),
        "events": [{"kind": e.kind, "source": e.source, "created_at": e.created_at} for e in events],
        "ledger_entries": [{"kind": e.kind, "amount_minor": e.amount_minor, "currency": e.currency,
                            "created_at": e.created_at} for e in entries],
    }
