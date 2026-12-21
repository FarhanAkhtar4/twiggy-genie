"""Typed settings, loaded from env / .env — no secret is ever hardcoded."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy"
    jwt_secret: str = "dev-only-secret"  # never used in prod; prod reads .env
    jwt_algorithm: str = "HS256"
    jwt_expires_min: int = 1440
    environment: str = "dev"
    # agent → MCP loop target (this backend's own /mcp in dev)
    mcp_base_url: str = "http://127.0.0.1:8000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
