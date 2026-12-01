"""Stage 1 integration fixtures. Each test owns its schema or SQLite file."""
import os
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from stage1.main import create_app


@pytest.fixture
def isolated_database(tmp_path):
    configured = os.getenv("TEST_DATABASE_URL")
    if not configured or make_url(configured).get_backend_name() == "sqlite":
        yield f"sqlite:///{tmp_path / 'stage1.sqlite3'}", None
        return

    url = make_url(configured)
    if url.get_backend_name() not in {"postgresql", "postgres"}:
        pytest.fail("Use a PostgreSQL TEST_DATABASE_URL, or SQLite for the quick offline suite.")
    url = url.set(drivername="postgresql+psycopg")
    schema = f"payconnect_s1_{uuid4().hex}"
    admin = create_engine(url)
    try:
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
        try:
            options = f"{url.query.get('options', '')} -csearch_path={schema}".strip()
            scoped = url.update_query_dict({"options": options})
            yield scoped.render_as_string(hide_password=False), schema
        finally:
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
    finally:
        admin.dispose()


@pytest.fixture
def database_url(isolated_database):
    return isolated_database[0]


@pytest.fixture(autouse=True)
def offline_configuration(monkeypatch):
    monkeypatch.setenv("MOCK_WEBHOOK_SECRET", "whsec_fixture_only_for_payconnect_tests")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_other_fixture_for_stripe")
    monkeypatch.setenv("PAYCONNECT_PROVIDER", "mock")
    monkeypatch.setenv("PAYCONNECT_ENV", "test")
    monkeypatch.delenv("PAYCONNECT_MERCHANT_KEYS", raising=False)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)


@pytest.fixture
def app(database_url):
    return create_app(database_url=database_url)


@pytest.fixture
def open_test_client(isolated_database):
    """Start an app, including its lifespan, and verify its actual session connection."""
    _, schema = isolated_database

    @contextmanager
    def open_app(application):
        with TestClient(application) as http:
            if schema is not None:
                with application.state.session_factory() as db:
                    assert db.scalar(text("SELECT current_schema()")) == schema
            yield http

    return open_app


@pytest.fixture
def client(app, open_test_client):
    with open_test_client(app) as http:
        yield http


@pytest.fixture
def client_for(database_url, open_test_client):
    def with_provider(provider):
        return open_test_client(create_app(database_url=database_url, provider=provider))

    return with_provider


@pytest.fixture
def session(client):
    with client.app.state.session_factory() as db:
        yield db


@pytest.fixture
def engine(client):
    with client.app.state.session_factory() as db:
        return db.get_bind()


@pytest.fixture
def merchant_a_headers():
    return {"X-API-Key": "pc_demo_01"}


@pytest.fixture
def merchant_b_headers():
    return {"X-API-Key": "pc_demo_02"}
