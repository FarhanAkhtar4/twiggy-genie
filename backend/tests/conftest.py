"""Shared test fixtures: real Postgres via DATABASE_URL, fresh schema per test.

Uses a transaction-per-test pattern: each test runs inside a connection-level
transaction that is rolled back, so tests stay isolated without recreating
tables. Order-sensitive tests that need committed rows use explicit flushes.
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
