from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..database import get_session
from ..providers.mock_provider import MockProvider
from . import services
from .models import Payment
from .schemas import CreatePayment, PaymentDetail, PaymentStatus, PaymentSummary

router = APIRouter(prefix="/payments", tags=["payments"])
DatabaseSession = Annotated[Session, Depends(get_session)]


@router.post("", response_model=PaymentSummary, status_code=201)
def create_payment(request: CreatePayment, session: DatabaseSession) -> Payment:
    return services.create_payment(session, request, MockProvider(request.mock_outcome))


@router.get("/{payment_id}", response_model=PaymentDetail)
def payment_detail(payment_id: UUID, session: DatabaseSession) -> Payment:
    return services.get_payment(session, payment_id, include_history=True)


@router.get("/{payment_id}/status", response_model=PaymentStatus)
def payment_status(payment_id: UUID, session: DatabaseSession) -> Payment:
    return services.get_payment(session, payment_id)


@router.post("/{payment_id}/refund", response_model=PaymentSummary)
def refund_payment(payment_id: UUID, session: DatabaseSession) -> Payment:
    return services.refund_payment(session, payment_id)
