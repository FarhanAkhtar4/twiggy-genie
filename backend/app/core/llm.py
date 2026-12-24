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
- `LLM_FALLBACK_PROVIDER` / `LLM_FALLBACK_API_KEY` / `LLM_FALLBACK_BASE_URL`
                   / `LLM_FALLBACK_MODEL` — optional second provider tried
                   once when the primary fails all attempts; same
                   PROVIDER_DEFAULTS lookup and {model, messages} contract.

Provider defaults (base URL, model):

| provider    | base URL                                          | model                          |
| ----------- | ------------------------------------------------- | ------------------------------ |
| gemini      | https://generativelanguage.googleapis.com/v1beta/openai | gemini-2.5-flash          |
| groq        | https://api.groq.com/openai/v1                    | llama-3.3-70b-versatile        |
| openrouter  | https://openrouter.ai/api/v1                      | meta-llama/llama-3.3-70b-instruct |
| openai      | https://api.openai.com/v1                         | gpt-4o-mini                    |

Behaviour contract (fast-fail budget, never a 3-minute hang):
- one completion given (system, prompt) → assistant text ("" on failure)
- 3 attempts total (timeout 15 s each) with short backoff (1.5 s, 3 s) —
  worst-case primary wait ≈ 50 s, then ONE fallback-provider attempt if
  configured (LLM_FALLBACK_*), then "" and a clean "LLM unavailable" SSE
- retry with linear backoff on 429/5xx/transport errors
- non-retryable statuses (401/400/…) → "" immediately (no pointless retries),
  logged WITH the provider's error body (first 500 chars, key redacted)
- no secret is ever logged or embedded in errors
- llm_ping(): one "ping" completion, 10 s timeout, no retries — backs the
  /api/health/llm diagnostic endpoint
"""

from __future__ import annotations

import asyncio
import json
import logging
import time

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


def resolve_fallback_llm() -> tuple[str, str, str, str] | None:
    """Resolve the fallback provider, or None when unconfigured/badly set.

    Same lookup rules as the primary: LLM_FALLBACK_BASE_URL /
    LLM_FALLBACK_MODEL override the provider's defaults.
    """
    s = get_settings()
    provider = (s.llm_fallback_provider or "").strip().lower()
    if not provider:
        return None
    if provider not in PROVIDER_DEFAULTS:
        log.warning("unknown LLM_FALLBACK_PROVIDER '%s' — fallback disabled",
                    provider)
        return None
    default_base, default_model = PROVIDER_DEFAULTS[provider]
    base_url = (s.llm_fallback_base_url or default_base).rstrip("/")
    model = s.llm_fallback_model or default_model
    endpoint = f"{base_url}/chat/completions"
    return endpoint, model, s.llm_fallback_api_key, provider


async def _chat_once(endpoint: str, api_key: str, model: str,
                     system: str, prompt: str,
                     timeout_s: float = 15.0) -> str:
    """One POST /chat/completions; raises LLMRetryable on 429/5xx/transport.

    Returns "" on a definitive failure (auth/bad request/empty content) so
    the agent loop degrades gracefully instead of crashing.
    """
    # Deliberately minimal payload: some providers reject unknown/unsupported
    # parameters with HTTP 400 (e.g. NVIDIA NIM rejects `temperature`).
    # No OpenAI `tools`/`tool_choice` — tool calling is prompt-based.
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
        # Bounded per request: a hung provider must never leave /api/chat
        # SSE pending indefinitely — timeout raises LLMRetryable → retry path.
        async with httpx.AsyncClient(timeout=timeout_s) as client:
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
                       retries: int = 3, backoff_s: float = 1.5) -> str:
    """One LLM completion (assistant text) via the configured provider.

    Fast-fail budget: 3 attempts (15 s timeout each) with short backoff
    (1.5 s, 3 s) — worst case ≈ 50 s on the primary. If the primary fails
    all attempts AND a fallback provider is configured, one fallback
    attempt is made. Returns "" when the key is missing, both providers
    fail, or the failure is definitive; the agent loop then yields a clean
    "LLM unavailable" SSE event.
    """
    endpoint, model, api_key, provider = resolve_llm()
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
            # straight to the fallback provider rather than pointlessly
            # re-sending the same rejected request
            break
        except LLMRetryable as e:
            log.info("LLM attempt %d/%d with %s failed (%s)",
                     attempt + 1, retries, provider, e)
        except Exception:  # never let the model provider crash the agent
            log.exception("unexpected LLM client error")
            break
        if attempt < retries - 1:
            await asyncio.sleep(backoff_s * (attempt + 1))

    # optional fallback provider: one clean attempt with the same contract
    fb = resolve_fallback_llm()
    if fb is None:
        return ""
    fb_endpoint, fb_model, fb_key, fb_provider = fb
    if not fb_key:
        log.warning("LLM_FALLBACK_PROVIDER set but LLM_FALLBACK_API_KEY "
                    "missing — fallback disabled")
        return ""
    log.info("primary LLM (%s) failed — trying fallback %s once",
             provider, fb_provider)
    try:
        content = await _chat_once(fb_endpoint, fb_key, fb_model,
                                   system, prompt)
        if content:
            return content
        return ""
    except LLMRetryable as e:
        log.info("LLM fallback (%s) failed (%s)", fb_provider, e)
    except Exception:  # never let the model provider crash the agent
        log.exception("unexpected LLM fallback client error")
    return ""


async def llm_ping() -> dict:
    """Diagnostic ping (backs /api/health/llm): one minimal "ping" completion,
    10 s timeout, no retries, no fallback.

    Returns {"ok": True, "provider", "model", "latency_ms"} on success or
    {"ok": False, "provider", "model", "error"} with a REDACTED summary —
    never the API key.
    """
    started = time.monotonic()
    endpoint, model, api_key, provider = resolve_llm()
    if not api_key:
        return {"ok": False, "provider": provider, "model": model,
                "error": "LLM_API_KEY not set"}
    try:
        content = await _chat_once(endpoint, api_key, model,
                                   "Reply with the single word: pong.",
                                   "ping", timeout_s=10.0)
    except LLMRetryable as e:
        return {"ok": False, "provider": provider, "model": model,
                "error": str(e)}
    except Exception as e:  # defensive: never crash the health endpoint
        return {"ok": False, "provider": provider, "model": model,
                "error": f"client error: {type(e).__name__}"}
    latency_ms = round((time.monotonic() - started) * 1000)
    if not content:
        return {"ok": False, "provider": provider, "model": model,
                "error": "provider returned no content (see server logs)"}
    return {"ok": True, "provider": provider, "model": model,
            "latency_ms": latency_ms}


def llm_status() -> dict:
    """Introspection helper (used by tests/README verification)."""
    endpoint, model, key, provider = resolve_llm()
    fb = resolve_fallback_llm()
    return {"provider": provider, "model": model, "endpoint": endpoint,
            "configured": bool(key),
            "fallback": (fb[3] if fb else None) or None}
