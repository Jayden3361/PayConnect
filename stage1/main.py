"""Run with: uvicorn stage1.main:app --reload"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import os
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from backend.swagger import install_swagger

from . import core, webhooks
from .db import Merchant, build_engine, get_session, initialize, require_merchant
from .providers import get_provider

SessionDep = Annotated[Session, Depends(get_session)]
MerchantDep = Annotated[Merchant, Depends(require_merchant)]
OperationKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128,
                                     description="Use a new unique key per operation; reuse it on retry.")]


class CreatePayment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_minor: int = Field(gt=0, lt=100_000_000, strict=True,
                              description="Integer pence or cents. 10000 represents £100.00 in GBP.")
    currency: Literal["GBP", "EUR", "USD"]
    mock_outcome: Literal["succeeded", "processing", "failed"] = Field(
        default="succeeded", description="Simulated outcome, or Stripe sandbox test-card selection.")


class FullRefund(BaseModel):
    """Stage 1 refunds the whole payment. A partial amount is rejected."""
    model_config = ConfigDict(extra="forbid")


class RecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: str = Field(min_length=1, max_length=160, description="Provider object ID from a verified webhook or the sandbox dashboard.")


class PaymentSummary(BaseModel):
    id: str
    merchant_id: str
    amount_minor: int
    currency: str
    status: Literal["processing", "succeeded", "failed", "refunded"]
    provider: str
    provider_id: str | None
    refund_status: Literal["processing", "succeeded", "failed", "needs_review"] | None


class EventView(BaseModel):
    kind: str
    source: str
    created_at: datetime


class LedgerView(BaseModel):
    kind: Literal["capture", "refund"]
    amount_minor: int
    currency: str
    created_at: datetime


class PaymentDetail(PaymentSummary):
    events: list[EventView]
    ledger_entries: list[LedgerView]


def create_app(database_url: str | None = None, provider=None, *, mock_webhook_secret=None,
               stripe_webhook_secret=None) -> FastAPI:
    engine = build_engine(database_url)

    @asynccontextmanager
    async def lifespan(app):
        initialize(engine)
        app.state.memory_lock = asyncio.Lock()
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(title="PayConnect · Stage 1", version="1.0", lifespan=lifespan, docs_url=None,
                  description="Synthetic card payments, merchant isolation, retry-safe requests and signed webhooks.")
    install_swagger(app)
    app.state.engine = engine
    app.state.session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    app.state.provider = provider if provider is not None else get_provider()
    app.state.mock_webhook_secret = mock_webhook_secret or os.getenv("MOCK_WEBHOOK_SECRET")
    app.state.stripe_webhook_secret = stripe_webhook_secret or os.getenv("STRIPE_WEBHOOK_SECRET")

    @app.middleware("http")
    async def request_context(request, call_next):
        # Untrusted client headers are not reused as log identities.
        request.state.request_id = uuid4().hex
        if isinstance(engine.pool, StaticPool):
            # An in-memory SQLite database shares one physical connection between requests.
            async with app.state.memory_lock:
                response = await call_next(request)
        else:
            response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.get("/health", tags=["health"])
    def health():
        return {"status": "ok"}

    @app.get("/ready", tags=["health"])
    def ready(session: SessionDep):
        session.execute(text("SELECT 1"))
        return {"status": "ready"}

    @app.post("/payments", status_code=201, response_model=PaymentSummary, tags=["payments"])
    def create(body: CreatePayment, key: OperationKey, merchant: MerchantDep, session: SessionDep):
        return core.create_payment(session, merchant.id, key, body.model_dump(), app.state.provider)

    @app.get("/payments/{payment_id}", response_model=PaymentDetail, tags=["payments"])
    def get_payment(payment_id: str, merchant: MerchantDep, session: SessionDep):
        return core.detail(session, core.payment_for(session, merchant.id, payment_id))

    @app.get("/payments/{payment_id}/status", response_model=PaymentSummary, tags=["payments"])
    def get_status(payment_id: str, merchant: MerchantDep, session: SessionDep):
        return core.poll(session, core.payment_for(session, merchant.id, payment_id), app.state.provider)

    @app.post("/payments/{payment_id}/refund", response_model=PaymentSummary, tags=["payments"])
    def refund(payment_id: str, key: OperationKey, merchant: MerchantDep, session: SessionDep,
               body: FullRefund | None = None):
        return core.refund_payment(session, merchant.id, payment_id, key, app.state.provider)

    @app.post("/operations/recover", response_model=PaymentSummary, tags=["payments"])
    def recover(body: RecoveryRequest, key: OperationKey, merchant: MerchantDep, session: SessionDep):
        """Bind an outstanding charge or refund using a verified provider lookup and the original key."""
        return core.recover_operation(session, merchant.id, key, body.provider_id, app.state.provider)

    app.include_router(webhooks.router)
    return app


app = create_app()
