import os
from collections.abc import Iterator

from dotenv import dotenv_values
from fastapi import Request
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session
from sqlalchemy.pool import StaticPool


class Base(DeclarativeBase):
    pass


def build_engine(database_url: str | None = None) -> Engine:
    default = "postgresql+psycopg://localhost/payconnect"
    url = make_url(database_url or os.getenv("DATABASE_URL") or dotenv_values(".env").get("DATABASE_URL") or default)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    if url.get_backend_name() == "sqlite":
        # An in-memory test database must share one connection across request threads.
        options = {"poolclass": StaticPool} if url.database in {None, "", ":memory:"} else {}
        return create_engine(url, connect_args={"check_same_thread": False}, **options)
    return create_engine(url, pool_pre_ping=True)


def get_session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine, expire_on_commit=False) as session:
        yield session
