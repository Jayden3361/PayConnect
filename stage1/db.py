"""Database tables and merchant authentication for Stage 1."""
from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone
import hashlib
import json
import os
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import (
    JSON, BigInteger, CheckConstraint, DateTime, ForeignKey, Integer, String,
    UniqueConstraint, create_engine, event, select,
)
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.pool import StaticPool


def new_id() -> str:
    return uuid4().hex


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Merchant(Base):
    __tablename__ = "s1_merchants"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)


class Payment(Base):
    __tablename__ = "s1_payments"
    __table_args__ = (
        CheckConstraint("amount_minor > 0"),
        CheckConstraint("status IN ('processing','succeeded','failed','refunded')"),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    merchant_id: Mapped[str] = mapped_column(ForeignKey(Merchant.id), index=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(16), default="processing")
    provider: Mapped[str] = mapped_column(String(16))
    provider_id: Mapped[str | None] = mapped_column(String(160), unique=True)
    provider_refund_id: Mapped[str | None] = mapped_column(String(160), unique=True)
    refund_status: Mapped[str | None] = mapped_column(String(16))
    refund_operation_id: Mapped[str | None] = mapped_column(String(32))
    prior_refund_ids: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PaymentEvent(Base):
    __tablename__ = "s1_payment_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey(Merchant.id), index=True)
    payment_id: Mapped[str] = mapped_column(ForeignKey(Payment.id), index=True)
    kind: Mapped[str] = mapped_column(String(48))
    source: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LedgerEntry(Base):
    __tablename__ = "s1_ledger_entries"
    __table_args__ = (
        UniqueConstraint("payment_id", "kind"),
        CheckConstraint("(kind='capture' AND amount_minor>0) OR (kind='refund' AND amount_minor<0)"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(ForeignKey(Merchant.id), index=True)
    payment_id: Mapped[str] = mapped_column(ForeignKey(Payment.id), index=True)
    kind: Mapped[str] = mapped_column(String(12))
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Idempotency(Base):
    __tablename__ = "s1_idempotency"
    __table_args__ = (UniqueConstraint("merchant_id", "key"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    merchant_id: Mapped[str] = mapped_column(ForeignKey(Merchant.id))
    key: Mapped[str] = mapped_column(String(128))
    operation: Mapped[str] = mapped_column(String(16))
    request_hash: Mapped[str] = mapped_column(String(64))
    provider_reference: Mapped[str | None] = mapped_column(String(160), index=True)
    payment_id: Mapped[str | None] = mapped_column(ForeignKey(Payment.id))
    status: Mapped[str] = mapped_column(String(16), default="processing")
    response: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


SEEDS = {"m_01": "Acme UK Retail", "m_02": "Beta Travel"}


def build_engine(database_url: str | None) -> Engine:
    url = make_url(database_url or os.getenv("PAYCONNECT_DATABASE_URL") or
                   os.getenv("DATABASE_URL") or "sqlite+pysqlite:///./payconnect-stage1.db")
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    if os.getenv("PAYCONNECT_ENV", "").lower() == "production" and url.get_backend_name() != "postgresql":
        raise ValueError("Production mode requires PostgreSQL.")
    if url.get_backend_name() == "postgresql":
        return create_engine(url, pool_pre_ping=True)
    if url.get_backend_name() != "sqlite":
        raise ValueError("This demo supports SQLite and PostgreSQL.")
    options = {"poolclass": StaticPool} if url.database in {None, "", ":memory:"} else {}
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30}, **options)

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def lock_sqlite(connection):
        # SQLite lacks SELECT FOR UPDATE. Reserve the write slot before checking state.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    return engine


def _seed_keys() -> dict[str, str]:
    raw = os.getenv("PAYCONNECT_MERCHANT_KEYS")
    production = os.getenv("PAYCONNECT_ENV", "").lower() == "production"
    keys = json.loads(raw) if raw else {m: "pc_demo_" + m[-2:] for m in SEEDS}
    if not isinstance(keys, dict) or set(keys) != set(SEEDS):
        raise ValueError("PAYCONNECT_MERCHANT_KEYS needs m_01 and m_02.")
    if any(not isinstance(key, str) or not key.strip() for key in keys.values()) or len(set(keys.values())) != 2:
        raise ValueError("Use two distinct, non-empty merchant keys.")
    if production and any(len(key) < 32 or key.startswith("pc_demo_") for key in keys.values()):
        raise ValueError("Provision private merchant keys of at least 32 characters in production.")
    return keys


def initialize(engine: Engine) -> None:
    keys = _seed_keys()
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(66107241)")
        Base.metadata.create_all(conn)
        # Application transitions append entries. Triggers also protect direct SQL updates/deletes.
        if engine.dialect.name == "postgresql":
            conn.exec_driver_sql("""
                CREATE OR REPLACE FUNCTION s1_immutable_ledger() RETURNS trigger AS $$
                BEGIN RAISE EXCEPTION 'posted ledger entries are append-only'; END;
                $$ LANGUAGE plpgsql
            """)
            conn.exec_driver_sql("DROP TRIGGER IF EXISTS s1_immutable ON s1_ledger_entries")
            conn.exec_driver_sql("CREATE TRIGGER s1_immutable BEFORE UPDATE OR DELETE ON s1_ledger_entries "
                                 "FOR EACH ROW EXECUTE FUNCTION s1_immutable_ledger()")
        else:
            for action in ("UPDATE", "DELETE"):
                conn.exec_driver_sql(f"CREATE TRIGGER IF NOT EXISTS s1_immutable_{action} "
                                     f"BEFORE {action} ON s1_ledger_entries BEGIN "
                                     "SELECT RAISE(ABORT,'posted ledger entries are append-only'); END")
        with Session(bind=conn) as session:
            for merchant_id, name in SEEDS.items():
                digest = hashlib.sha256(keys[merchant_id].encode()).hexdigest()
                merchant = session.get(Merchant, merchant_id)
                if merchant is None:
                    session.add(Merchant(id=merchant_id, name=name, key_hash=digest))
                else:
                    merchant.key_hash = digest
            session.flush()


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.session_factory() as session:
        yield session


def require_merchant(
    session: Annotated[Session, Depends(get_session)],
    key: Annotated[str | None, Header(alias="X-API-Key")] = None,
) -> Merchant:
    digest = hashlib.sha256((key or "").encode()).hexdigest()
    merchant = session.scalar(select(Merchant).where(Merchant.key_hash == digest))
    if merchant is None:
        raise HTTPException(401, "A valid merchant API key is required.")
    return merchant
