from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session, joinedload

from ..ledger.models import LedgerEntry
from ..providers.base import PaymentProvider
from .models import Payment, PaymentEvent
from .schemas import CURRENCY_EXPONENTS, CreatePayment


class PaymentNotFound(Exception):
    pass


class RefundConflict(Exception):
    pass


def ledger_entry(payment: Payment, entry_type: str, amount_minor: int) -> LedgerEntry:
    return LedgerEntry(entry_type=entry_type, amount_minor=amount_minor,
                       currency=payment.currency, currency_exponent=payment.currency_exponent)


def create_payment(session: Session, request: CreatePayment, provider: PaymentProvider) -> Payment:
    outcome = provider.charge(amount_minor=request.amount_minor, currency=request.currency)
    with session.begin():
        payment = Payment(
            amount_minor=request.amount_minor,
            currency=request.currency,
            currency_exponent=CURRENCY_EXPONENTS[request.currency],
            status=outcome,
        )
        payment.events = [PaymentEvent(event_type="payment_created"),
                          PaymentEvent(event_type=f"payment_{outcome}")]
        if outcome == "succeeded":
            payment.ledger_entries.append(ledger_entry(payment, "capture", payment.amount_minor))
        session.add(payment)
    return payment


def get_payment(session: Session, payment_id: UUID, *, include_history: bool = False) -> Payment:
    query = select(Payment).where(Payment.id == payment_id)
    if include_history:
        # One query gives status, events and ledger entries from the same snapshot.
        query = query.options(joinedload(Payment.events), joinedload(Payment.ledger_entries))
    payment = session.execute(query).unique().scalar_one_or_none()
    if payment is None:
        raise PaymentNotFound
    return payment


def refund_payment(session: Session, payment_id: UUID) -> Payment:
    with session.begin():
        # Only one concurrent request can transition a captured payment to refunded.
        statement = (update(Payment)
                     .where(Payment.id == payment_id, Payment.status == "succeeded")
                     .values(status="refunded").returning(Payment))
        payment = session.scalars(statement).one_or_none()
        if payment is None:
            existing = get_payment(session, payment_id)
            raise RefundConflict(f"Cannot refund a payment with status '{existing.status}'.")
        entry = ledger_entry(payment, "refund", -payment.amount_minor)
        entry.payment_id = payment.id
        session.add_all([entry, PaymentEvent(payment_id=payment.id, event_type="payment_refunded")])
    return payment
