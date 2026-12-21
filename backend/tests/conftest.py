"""Shared test fixtures: real Postgres via DATABASE_URL, fresh schema per test.

Uses a transaction-per-test pattern: each test runs inside a connection-level
transaction that is rolled back, so tests stay isolated without recreating
tables. Order-sensitive tests that need committed rows use explicit flushes.

`api` is session-scoped and shared by ALL test modules: the composed app's
MCP session manager can only start once per process, so exactly one
TestClient lifespan exists per pytest run; per-test DB isolation is kept by
swapping the get_session override to the active transactional session.
"""

import os

import pytest
from sqlalchemy import text
from sqlmodel import Session

os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://twiggy@127.0.0.1:55432/twiggy"
)

from app.core.db import engine  # noqa: E402
import app.models  # noqa: E402,F401 — registers tables on metadata
from sqlmodel import SQLModel  # noqa: E402

# shared: current transactional session for the active test
_ACTIVE_SESSION: list = []


def _get_session_override():
    """Dependency override that yields the active test's session."""
    yield _ACTIVE_SESSION[0] if _ACTIVE_SESSION else None


@pytest.fixture(scope="session", autouse=True)
def _schema() -> None:
    SQLModel.metadata.drop_all(engine)
    SQLModel.metadata.create_all(engine)


@pytest.fixture
def session() -> Session:
    """Each test gets a session whose outer transaction is rolled back."""
    conn = engine.connect()
    trans = conn.begin()
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        yield s
    finally:
        s.close()
        trans.rollback()
        conn.close()


@pytest.fixture(autouse=True)
def _bind_session(session: Session):
    """Point the shared TestClient at this test's transactional session."""
    _ACTIVE_SESSION.clear()
    _ACTIVE_SESSION.append(session)
    yield
    _ACTIVE_SESSION.clear()


@pytest.fixture(scope="session")
def api():
    """Single TestClient for the whole run (one app lifespan, MCP included)."""
    from fastapi.testclient import TestClient
    import app.core.db
    from app.main import app as fastapi_app

    fastapi_app.dependency_overrides[app.core.db.get_session] = _get_session_override
    with TestClient(fastapi_app) as client:
        yield client
    fastapi_app.dependency_overrides.clear()
