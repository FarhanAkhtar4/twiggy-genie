"""Engine/session wiring. Importing app.models registers all tables on metadata."""

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlmodel import Session

from app.core.config import get_settings

settings = get_settings()

# pool_pre_ping: survive database restarts in long-lived dev/prod processes.
engine = create_engine(settings.database_url, pool_pre_ping=True)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed."""
    with Session(engine) as session:
        yield session
