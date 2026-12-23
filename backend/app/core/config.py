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

    # comma-separated allowed CORS origins for the frontend
    cors_origins: str = "https://twiggy-genie-peach.vercel.app,http://localhost:3000"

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

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
