"""OpenAI-compatible LLM client (httpx) — the Genie agent's model provider.

Replaces the local `z-ai` CLI subprocess so the agent works inside any
container (Render/Railway). Configuration is entirely env-driven:

- `LLM_PROVIDER`  gemini | groq | openrouter | openai (default `openai`)
- `LLM_API_KEY`    required for live calls; without it `llm_complete`
                   returns "" and the agent surfaces "LLM unavailable"
                   (graceful degradation, same as before).
- `LLM_MODEL`      "" → sensible default per provider (see table below).
- `LLM_BASE_URL`   "" → auto-derived per provider; overridable for any
                   custom OpenAI-compatible endpoint.
- `LLM_EXTRA_HEADERS` optional JSON object of extra headers for custom
                   gateways (e.g. `{"HTTP-Referer": "https://mysite"}`);
                   ignored unless LLM_BASE_URL is overridden.

Provider defaults (base URL, model):

| provider    | base URL                                          | model                          |
| ----------- | ------------------------------------------------- | ------------------------------ |
| gemini      | https://generativelanguage.googleapis.com/v1beta/openai | gemini-2.5-flash          |
| groq        | https://api.groq.com/openai/v1                    | llama-3.3-70b-versatile        |
| openrouter  | https://openrouter.ai/api/v1                      | meta-llama/llama-3.3-70b-instruct |
| openai      | https://api.openai.com/v1                         | gpt-4o-mini                    |

Behaviour contract (identical to the old CLI client, plus diagnostics):
- one completion given (system, prompt) → assistant text ("" on failure)
- retry with linear backoff on 429/5xx/transport errors, exhausted → ""
- non-retryable statuses (401/400/…) → "" immediately (no pointless retries),
  logged WITH the provider's error body (first 500 chars, key redacted)
- 25 s per-request timeout — a hung provider can never leave /api/chat
  SSE pending indefinitely
- no secret is ever logged or embedded in errors
"""

from __future__ import annotations

import asyncio
import json
import logging

import httpx

from app.core.config import get_settings

log = logging.getLogger(__name__)

# provider → (default base URL, default model)
PROVIDER_DEFAULTS: dict[str, tuple[str, str]] = {
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "gemini-2.5-flash",
    ),
    "groq": (
        "https://api.groq.com/openai/v1",
        "llama-3.3-70b-versatile",
    ),
    "openrouter": (
        "https://openrouter.ai/api/v1",
        "meta-llama/llama-3.3-70b-instruct",
    ),
    "openai": (
        "https://api.openai.com/v1",
        "gpt-4o-mini",
    ),
}

# statuses worth retrying (rate limits + transient server errors)
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


class LLMRetryable(Exception):
    """Transient failure (429/5xx/transport) — caller should retry."""


def _extra_headers() -> dict:
    """Optional extra headers for custom gateways (LLM_EXTRA_HEADERS)."""
    s = get_settings()
    if not s.llm_extra_headers:
        return {}
    try:
        parsed = json.loads(s.llm_extra_headers)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        log.warning("LLM_EXTRA_HEADERS is not valid JSON — ignored")
        return {}


def resolve_llm() -> tuple[str, str, str, str]:
    """Resolve (endpoint, model, api_key, provider) from settings.

    Base URL auto-derives from the provider unless LLM_BASE_URL overrides it;
    the model defaults per provider unless LLM_MODEL overrides it.
    """
    s = get_settings()
    provider = (s.llm_provider or "openai").strip().lower()
    if provider not in PROVIDER_DEFAULTS:
        raise ValueError(
            f"unknown LLM_PROVIDER '{provider}' — expected one of "
            f"{sorted(PROVIDER_DEFAULTS)}"
        )
    default_base, default_model = PROVIDER_DEFAULTS[provider]
    base_url = (s.llm_base_url or default_base).rstrip("/")
    model = s.llm_model or default_model
    endpoint = f"{base_url}/chat/completions"
    return endpoint, model, s.llm_api_key, provider


async def _chat_once(endpoint: str, api_key: str, model: str,
                     system: str, prompt: str) -> str:
    """One POST /chat/completions; raises LLMRetryable on 429/5xx/transport.

    Returns "" on a definitive failure (auth/bad request/empty content) so
    the agent loop degrades gracefully instead of crashing.
    """
    # Deliberately minimal payload: some providers reject unknown/unsupported
    # parameters with HTTP 400 (e.g. NVIDIA NIM rejects `temperature`).
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        **_extra_headers(),
    }
    try:
        # 25 s per request: a hung provider must never leave /api/chat SSE
        # pending indefinitely — timeout raises LLMRetryable → retry/"" path.
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(endpoint, headers=headers, json=payload)
    except httpx.HTTPError as e:  # transport-level: timeouts, DNS, resets
        raise LLMRetryable(f"transport error: {type(e).__name__}") from e
    if resp.status_code in RETRYABLE_STATUSES:
        raise LLMRetryable(f"HTTP {resp.status_code}")
    if resp.status_code != 200:
        # 401/403/404/400…: definitive — retrying cannot help. Log the
        # status AND the provider's error body (first 500 chars) with the
        # API key redacted so Render logs show the exact provider reason.
        body = resp.text[:500]
        if api_key and api_key in body:
            body = body.replace(api_key, "[REDACTED]")
        log.warning("LLM provider returned HTTP %s (not retryable) :: %s",
                    resp.status_code, body)
        return ""
    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        log.warning("LLM response not parseable as OpenAI chat completion")
        return ""
    return content or ""


async def llm_complete(system: str, prompt: str,
                      retries: int = 5, backoff_s: float = 8.0) -> str:
    """One LLM completion (assistant text) via the configured provider.

    Retries with linear backoff on transient errors (429/5xx/transport) —
    provider APIs rate-limit under the eval harness load. Returns "" when
    the key is missing, the failure is definitive, or retries are exhausted;
    the agent loop then yields a clean "LLM unavailable" SSE event.
    """
    endpoint, model, api_key, _provider = resolve_llm()
    if not api_key:
        log.warning("LLM_API_KEY not set — live LLM disabled")
        return ""
    for attempt in range(retries):
        try:
            content = await _chat_once(endpoint, api_key, model,
                                       system, prompt)
            if content:
                return content
            # definitive failure (non-retryable status / bad payload) → bail
            return ""
        except LLMRetryable as e:
            log.info("LLM attempt %d/%d failed (%s)",
                     attempt + 1, retries, e)
        except Exception:  # never let the model provider crash the agent
            log.exception("unexpected LLM client error")
            return ""
        if attempt < retries - 1:
            await asyncio.sleep(backoff_s * (attempt + 1))
    return ""


def llm_status() -> dict:
    """Introspection helper (used by tests/README verification)."""
    endpoint, model, key, provider = resolve_llm()
    return {"provider": provider, "model": model, "endpoint": endpoint,
            "configured": bool(key)}
