"""Shared test fixtures: real Postgres via TEST_DATABASE_URL, fresh schema per run.

Test isolation (v2):
- conftest rewrites DATABASE_URL to a dedicated TEST database (default
  `twiggy_test` on the same server) BEFORE app.core.db is imported, so the
  engine never touches the main database. Running pytest can no longer drop
  the seeded official dataset.
- the test database (and its tables) is created/dropped per pytest run.
- transaction-per-test: each test runs inside a connection-level
  transaction that is rolled back, so tests stay isolated without
  recreating tables. Order-sensitive tests that need committed rows use
  explicit flushes.

`api` is session-scoped and shared by ALL test modules: the composed app's
MCP session manager can only start once per process, so exactly one
TestClient lifespan exists per pytest run; per-test DB isolation is kept by
swapping the get_session override to the active transactional session.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlmodel import Session, SQLModel

_DEFAULT_MAIN = "postgresql+psycopg://twiggy@127.0.0.1:55432/twiggy"


def _test_url_from(url: str) -> str:
    """twiggy -> twiggy_test on the same host/port/user."""
    if url.endswith("/twiggy_test"):
        return url
    base, _, dbname = url.rpartition("/")
    return f"{base}/{dbname}_test"


main_url = os.environ.get("DATABASE_URL", _DEFAULT_MAIN)
# explicit override wins; otherwise derive <db>_test from the main URL
test_url = os.environ.pop("TEST_DATABASE_URL", None) or _test_url_from(main_url)

# MUST be set before importing app.core.db (module-level engine)
os.environ["DATABASE_URL"] = test_url

import app.models  # noqa: E402,F401 — registers tables on metadata
from app.core.db import engine  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema() -> None:
    """Create a clean test database (dropping any previous one).

    Uses a maintenance connection to the server's default database with
    the same credentials as the test URL.
    """
    from sqlalchemy.engine.url import make_url
    u = make_url(test_url)
    admin = create_engine(
        u.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{u.database}"'))
        c.execute(text(f'CREATE DATABASE "{u.database}"'))
    admin.dispose()

    SQLModel.metadata.create_all(engine)

    # seed the official dataset into the test DB so tests see real data
    import logging
    from sqlmodel import Session as _S
    from app.seed.generate_synthetic_data import DATA_DIR
    from app.seed.loader import load_all
    logging.getLogger("app.seed").setLevel(logging.WARNING)
    with _S(engine) as s:
        load_all(s, DATA_DIR)


@pytest.fixture
def session() -> Session:
    """Each test gets a session whose outer transaction is rolled back."""
    from sqlmodel import Session
    conn = engine.connect()
    trans = conn.begin()
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        yield s
    finally:
        s.close()
        trans.rollback()
        conn.close()


# shared: current transactional session for the active test
_ACTIVE_SESSION: list = []


def _get_session_override():
    """Dependency override that yields the active test's session."""
    yield _ACTIVE_SESSION[0] if _ACTIVE_SESSION else None


@pytest.fixture(autouse=True)
def _bind_session(session):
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
