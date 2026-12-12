"""Test fixtures. Uses a real local Postgres (TEST_DATABASE_URL), never a mock."""

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from cradle.auth.google import GoogleClient, get_google
from cradle.core.config import get_settings
from cradle.core.db import get_db, get_engine
from cradle.main import create_app
from tests.conftest_env import CLIENT_ID
from tests.google_stub import GoogleStub

API_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def database():
    """Rebuild the test database from empty with the real migrations, so every run proves they apply."""
    # macOS writes ._ sidecar files on exFAT drives; Alembic would try to import them.
    for sidecar in (API_DIR / "alembic").rglob("._*"):
        sidecar.unlink()
    config = Config(str(API_DIR / "alembic.ini"))
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    yield get_engine()


@pytest.fixture
def db(database):
    """A session whose changes are rolled back after each test."""
    connection = database.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def settings():
    return get_settings()


def make_app(db_session: Session, google: GoogleStub | None = None) -> FastAPI:
    """The real app, with the test's rolled back session and, optionally, the fake Google."""
    app = create_app()

    def _test_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_db] = _test_db
    if google is not None:
        fake = GoogleClient(CLIENT_ID, "test-client-secret", transport=httpx.MockTransport(google.handler))
        app.dependency_overrides[get_google] = lambda: fake
    return app


@pytest.fixture
def google():
    return GoogleStub()


@pytest.fixture
def client(db, google):
    with TestClient(make_app(db, google), base_url="http://testserver") as c:
        yield c
