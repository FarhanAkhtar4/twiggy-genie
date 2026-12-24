"""Typed settings, loaded from env / .env — no secret is ever hardcoded."""

import os
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


def _clean_origins(raw: list[str]) -> list[str]:
    """Strip whitespace and trailing slashes from configured origins."""
    return [o.strip().rstrip("/") for o in raw if o and o.strip()]


def _default_mcp_base_url() -> str:
    """Agent → MCP loop target when MCP_BASE_URL is unset.

    Render/Railway inject $PORT (e.g. 10000) and uvicorn binds to it —
    deriving the port from PORT keeps the agent's self-calls to /mcp
    working without any env configuration. Falls back to 8000 for local
    dev. An explicit MCP_BASE_URL always wins.
    """
    return f"http://127.0.0.1:{os.getenv('PORT', '8000')}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy"
    jwt_secret: str = "dev-only-secret"  # never used in prod; prod reads .env
    jwt_algorithm: str = "HS256"
    jwt_expires_min: int = 1440
    environment: str = "dev"
    # agent → MCP loop target; default follows $PORT (Render sets 10000)
    mcp_base_url: str = _default_mcp_base_url()

    # CORS: comma-separated list of browser origins allowed to call the API.
    # Vercel prod URL + local dev. "*" only if explicitly set in env.
    cors_origins: str = (
        "https://twiggy-genie-peach.vercel.app,"
        "http://localhost:3000,"
        "http://127.0.0.1:3000"
    )

    # LLM for the Genie agent — any OpenAI-compatible endpoint (httpx).
    # provider → (default base URL, default model) resolved in core/llm.py;
    # base URL and model are overridable for custom endpoints.
    llm_provider: str = "openai"          # gemini | groq | openrouter | openai
    llm_api_key: str = ""                 # required for live LLM calls
    llm_model: str = ""                   # "" → provider default
    llm_base_url: str = ""                # "" → provider default
    # optional JSON object of extra headers for custom gateways, e.g.
    # LLM_EXTRA_HEADERS='{"X-Custom-Header": "value"}'
    llm_extra_headers: str = ""

    # Optional fallback provider tried ONCE when the primary fails all its
    # attempts (timeout/429/5xx/non-200); same PROVIDER_DEFAULTS lookup
    # and {model, messages} contract. Unset → no fallback.
    llm_fallback_provider: str = ""      # gemini | groq | openrouter | openai
    llm_fallback_api_key: str = ""
    llm_fallback_base_url: str = ""       # "" → provider default
    llm_fallback_model: str = ""          # "" → provider default


@lru_cache
def get_settings() -> Settings:
    return Settings()


def cors_origins_list() -> list[str]:
    """Parsed, cleaned CORS origin list (splits the CSV setting)."""
    return _clean_origins(get_settings().cors_origins.split(","))
