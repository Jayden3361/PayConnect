from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ..providers.base import ChargeOutcome

Currency = Literal["GBP", "USD", "EUR", "USDC"]
Status = Literal["succeeded", "failed", "refunded"]
CURRENCY_EXPONENTS = {"GBP": 2, "USD": 2, "EUR": 2, "USDC": 6}


class CreatePayment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_minor: int = Field(gt=0, le=2**63 - 1, strict=True, description="Positive amount in the currency's smallest unit.")
    currency: Currency
    mock_outcome: ChargeOutcome = "succeeded"


class PaymentStatus(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    status: Status


class PaymentSummary(PaymentStatus):
    amount_minor: int
    currency: Currency
    currency_exponent: int


class EventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    event_type: str
    created_at: datetime


class LedgerEntryView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    entry_type: Literal["capture", "refund"]
    amount_minor: int
    currency: Currency
    currency_exponent: int
    created_at: datetime


class PaymentDetail(PaymentSummary):
    events: list[EventView]
    ledger_entries: list[LedgerEntryView]
