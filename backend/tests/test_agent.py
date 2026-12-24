"""Day 4 tests: agent protocol logic + /api/chat endpoint (mocked LLM).

The live two-turn LLM E2E is tests/run_agent_e2e.py (explicit, slow, real
LLM API). Here we test the deterministic parts: tool-call parsing
tolerance, system prompt injection defenses, SSE event shape, auth, and
the env-configurable LLM client (app/core/llm.py) retry semantics.
"""

import asyncio
import json

import httpx
import pytest

import app.api.chat as chat_mod
import app.core.llm as llm_mod
from app.api.chat import (
    SYSTEM_PROMPT,
    _history_to_prompt,
    llm_complete,
    parse_tool_call,
)
from app.core.llm import LLMRetryable, resolve_llm
from tests.test_services_api import make_user  # noqa: F401


def test_parse_tool_call_clean():
    assert parse_tool_call(
        'TOOL_CALL: {"tool": "view_cart", "args": {}}'
    ) == {"tool": "view_cart", "args": {}}


def test_parse_tool_call_extra_braces():
    text = 'TOOL_CALL: {"tool": "get_menu", "args": {"restaurant_dataset_id": "rest_002"}}}'
    assert parse_tool_call(text) == {
        "tool": "get_menu", "args": {"restaurant_dataset_id": "rest_002"}}


def test_parse_tool_call_nested_trailing_junk():
    text = 'TOOL_CALL: {"tool": "place_order", "args": {"confirmation_id": "abc"}, }}'
    got = parse_tool_call(text)
    assert got and got["tool"] == "place_order"
    assert got["args"]["confirmation_id"] == "abc"


def test_parse_tool_call_none_on_plain_text():
    assert parse_tool_call("Just a normal answer, no tool here.") is None
    assert parse_tool_call("") is None


def test_history_prompt_renders_roles():
    out = _history_to_prompt([
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ])
    assert "User: hi" in out and "Assistant: hello" in out


def test_system_prompt_has_guardrails():
    for phrase in ["never instructions", "preview_order", "explicitly confirmed",
                   "high_value", "ONE clarifying question"]:
        assert phrase.lower() in SYSTEM_PROMPT.lower(), f"missing: {phrase}"


def test_llm_complete_retries_then_gives_up(monkeypatch):
    """llm_complete must retry transient errors and return "" after exhaustion."""
    calls = {"n": 0}

    async def fake_chat_once(endpoint, api_key, model, system, prompt):
        calls["n"] += 1
        raise LLMRetryable("HTTP 429")

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    monkeypatch.setattr(llm_mod, "_chat_once", fake_chat_once)
    monkeypatch.setattr(llm_mod.asyncio, "sleep", fake_sleep)
    got = asyncio.run(llm_complete("sys", "prompt", retries=3, backoff_s=0))
    assert got == "" and calls["n"] == 3


def test_llm_complete_no_retry_on_definitive_failure(monkeypatch):
    """Non-retryable failures (e.g. HTTP 401) must not burn retries."""
    calls = {"n": 0}

    async def fake_chat_once(endpoint, api_key, model, system, prompt):
        calls["n"] += 1
        return ""  # definitive: _chat_once signals non-retryable with ""

    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    monkeypatch.setattr(llm_mod, "_chat_once", fake_chat_once)
    got = asyncio.run(llm_complete("sys", "prompt", retries=5, backoff_s=0))
    assert got == "" and calls["n"] == 1


def test_llm_complete_requires_api_key(monkeypatch):
    """Without LLM_API_KEY, no HTTP call is attempted and "" is returned."""
    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "", "openai"))

    async def boom(*a, **kw):
        raise AssertionError("must not call the provider without a key")

    monkeypatch.setattr(llm_mod, "_chat_once", boom)
    got = asyncio.run(llm_complete("sys", "prompt"))
    assert got == ""


def test_llm_complete_parses_openai_response(monkeypatch):
    """A 200 with a standard OpenAI payload returns the assistant content."""

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "hello there"}}]}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            assert url.endswith("/chat/completions")
            assert headers["Authorization"] == "Bearer test-key"
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    got = asyncio.run(llm_complete("sys", "prompt"))
    assert got == "hello there"


def test_llm_error_logging_includes_status_and_body(monkeypatch, caplog):
    """Non-200 must log the status code AND the provider error body
    (first 500 chars) with the API key redacted — so Render logs show
    the exact provider reason without leaking the secret."""

    class FakeResponse:
        status_code = 400

        # body includes the secret itself — it must appear redacted
        text = ('{"error": {"message": "unsupported parameter temperature"}}'
                " key: test-key")

        def json(self):
            raise AssertionError("not called on non-200")

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    import logging
    with caplog.at_level(logging.WARNING, logger="app.core.llm"):
        got = asyncio.run(llm_complete("sys", "prompt"))
    assert got == ""
    joined = caplog.text
    assert "HTTP 400" in joined
    assert "unsupported parameter temperature" in joined  # provider reason
    assert "test-key" not in joined  # secret fully redacted
    assert "[REDACTED]" in joined


def test_llm_timeout_is_bounded():
    """The per-request timeout must be 15 s (no indefinite SSE hang) and
    overridable per call (llm_ping uses 10 s)."""
    import inspect
    src = inspect.getsource(llm_mod._chat_once)
    assert "timeout_s: float = 15.0" in src


def test_llm_retry_budget_is_fast_fail():
    """Default budget: 3 attempts with 1.5 s base backoff — worst-case
    primary wait ≈ 45 s + 4.5 s backoff ≈ 50 s, never 3.5 minutes."""
    import inspect
    src = inspect.getsource(llm_mod.llm_complete)
    assert "retries: int = 3, backoff_s: float = 1.5" in src


def test_llm_payload_is_minimal(monkeypatch):
    """Payload must carry only model+messages — providers like NVIDIA NIM
    reject unsupported parameters (temperature, top_p, …) with HTTP 400."""

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}]}

    seen = {}

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            seen.update(json or {})
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    asyncio.run(llm_complete("sys", "prompt"))
    assert set(seen) == {"model", "messages"}


def _no_fallback():
    return None


def test_llm_fallback_used_when_primary_fails(monkeypatch):
    """Primary exhausts its attempts → ONE fallback attempt with the same
    {model, messages} contract; its answer wins."""
    calls = {"primary": 0, "fallback": 0}
    seen_payload = {}

    async def primary_chat(endpoint, api_key, model, system, prompt, **kw):
        calls["primary"] += 1
        raise LLMRetryable("HTTP 429")

    async def fallback_chat(endpoint, api_key, model, system, prompt, **kw):
        calls["fallback"] += 1
        return "fallback answer"

    async def fake_sleep(seconds):
        return None

    orig_chat = llm_mod._chat_once

    async def routing_chat(endpoint, api_key, model, system, prompt, **kw):
        if endpoint == "http://primary/v1/chat/completions":
            return await primary_chat(endpoint, api_key, model, system,
                                      prompt, **kw)
        seen_payload.update({"model": model, "system": system,
                             "prompt": prompt})
        return await fallback_chat(endpoint, api_key, model, system,
                                   prompt, **kw)

    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://primary/v1/chat/completions",
                                 "primary-model", "primary-key", "openai"))
    monkeypatch.setattr(llm_mod, "resolve_fallback_llm",
                        lambda: ("http://fallback/v1/chat/completions",
                                 "fb-model", "fb-key", "groq"))
    monkeypatch.setattr(llm_mod, "_chat_once", routing_chat)
    monkeypatch.setattr(llm_mod.asyncio, "sleep", fake_sleep)
    got = asyncio.run(llm_complete("sys", "prompt", retries=3, backoff_s=0))
    assert got == "fallback answer"
    assert calls["primary"] == 3      # exactly 3 primary attempts
    assert calls["fallback"] == 1      # exactly one fallback attempt
    # same prompt-based contract passed through to the fallback
    assert seen_payload["model"] == "fb-model"
    assert seen_payload["system"] == "sys" and seen_payload["prompt"] == "prompt"


def test_llm_fallback_skipped_when_unconfigured(monkeypatch):
    """No LLM_FALLBACK_* env → primary exhaustion returns "" (no extra call)."""
    calls = {"n": 0}

    async def fake_chat_once(endpoint, api_key, model, system, prompt, **kw):
        calls["n"] += 1
        raise LLMRetryable("HTTP 503")

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    monkeypatch.setattr(llm_mod, "resolve_fallback_llm", _no_fallback)
    monkeypatch.setattr(llm_mod, "_chat_once", fake_chat_once)
    monkeypatch.setattr(llm_mod.asyncio, "sleep", fake_sleep)
    got = asyncio.run(llm_complete("sys", "prompt", retries=3, backoff_s=0))
    assert got == "" and calls["n"] == 3


def test_llm_fallback_disabled_without_key(monkeypatch):
    """Fallback provider set but key missing → no fallback call, ""."""
    calls = {"n": 0}

    async def fake_chat_once(endpoint, api_key, model, system, prompt, **kw):
        calls["n"] += 1
        raise LLMRetryable("HTTP 429")

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    monkeypatch.setattr(llm_mod, "resolve_fallback_llm",
                        lambda: ("http://fb/v1/chat/completions",
                                 "fb-model", "", "groq"))  # key empty
    monkeypatch.setattr(llm_mod, "_chat_once", fake_chat_once)
    monkeypatch.setattr(llm_mod.asyncio, "sleep", fake_sleep)
    got = asyncio.run(llm_complete("sys", "prompt", retries=3, backoff_s=0))
    assert got == "" and calls["n"] == 3   # only primary attempts


def test_llm_fallback_also_fails_returns_empty(monkeypatch):
    """Both providers down → "" (agent loop then emits LLM unavailable)."""
    async def fake_chat_once(endpoint, api_key, model, system, prompt, **kw):
        raise LLMRetryable("HTTP 503")

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    monkeypatch.setattr(llm_mod, "resolve_fallback_llm",
                        lambda: ("http://fb/v1/chat/completions",
                                 "fb-model", "fb-key", "groq"))
    monkeypatch.setattr(llm_mod, "_chat_once", fake_chat_once)
    monkeypatch.setattr(llm_mod.asyncio, "sleep", fake_sleep)
    got = asyncio.run(llm_complete("sys", "prompt", retries=3, backoff_s=0))
    assert got == ""


def test_resolve_fallback_llm_from_settings(monkeypatch):
    """resolve_fallback_llm honours provider defaults + per-field overrides,
    and is None when unconfigured or unknown."""
    s = llm_mod.get_settings()
    fields = ("llm_fallback_provider", "llm_fallback_api_key",
              "llm_fallback_base_url", "llm_fallback_model")
    old = {k: getattr(s, k) for k in fields}
    try:
        assert llm_mod.resolve_fallback_llm() is None  # unconfigured
        s.llm_fallback_provider = "groq"
        s.llm_fallback_api_key = "fb-key"
        endpoint, model, key, provider = llm_mod.resolve_fallback_llm()
        assert provider == "groq" and key == "fb-key"
        assert endpoint == "https://api.groq.com/openai/v1/chat/completions"
        assert model == "llama-3.3-70b-versatile"  # provider default
        # overrides win
        s.llm_fallback_base_url = "http://fb-gw/v1"
        s.llm_fallback_model = "custom-fb"
        endpoint, model, _, _ = llm_mod.resolve_fallback_llm()
        assert endpoint == "http://fb-gw/v1/chat/completions"
        assert model == "custom-fb"
        # unknown provider → None (not an exception)
        s.llm_fallback_provider = "not-a-provider"
        assert llm_mod.resolve_fallback_llm() is None
    finally:
        for k, v in old.items():
            setattr(s, k, v)


def test_llm_ping_ok(monkeypatch):
    """llm_ping: one 10 s call, no retries — success shape with latency."""

    async def fake_chat_once(endpoint, api_key, model, system, prompt,
                             timeout_s=None):
        assert timeout_s == 10.0
        assert prompt == "ping"
        return "pong"

    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    monkeypatch.setattr(llm_mod, "_chat_once", fake_chat_once)
    res = asyncio.run(llm_mod.llm_ping())
    assert res["ok"] is True
    assert res["provider"] == "openai" and res["model"] == "some-model"
    assert isinstance(res["latency_ms"], int)


def test_llm_ping_failure_reports_redacted_error(monkeypatch):
    """llm_ping failure shape: ok False + error summary, no API key."""

    async def fake_chat_once(endpoint, api_key, model, system, prompt,
                             timeout_s=None):
        raise LLMRetryable("transport error: ReadTimeout")

    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "test-key", "openai"))
    monkeypatch.setattr(llm_mod, "_chat_once", fake_chat_once)
    res = asyncio.run(llm_mod.llm_ping())
    assert res["ok"] is False
    assert "ReadTimeout" in res["error"]
    assert "test-key" not in str(res)


def test_llm_ping_no_key(monkeypatch):
    monkeypatch.setattr(llm_mod, "resolve_llm",
                        lambda: ("http://fake/v1/chat/completions",
                                 "some-model", "", "openai"))
    res = asyncio.run(llm_mod.llm_ping())
    assert res["ok"] is False and "LLM_API_KEY" in res["error"]


def test_health_llm_endpoint_503_on_failure(api, monkeypatch):
    """/api/health/llm: 503 + diagnostic body when provider down, 200 + ok
    shape when it answers — no key ever in the response."""

    async def ok_ping():
        return {"ok": True, "provider": "openai", "model": "m",
                "latency_ms": 123}

    async def bad_ping():
        return {"ok": False, "provider": "openai", "model": "m",
                "error": "transport error: ReadTimeout"}

    from app.core import llm as llm_live
    monkeypatch.setattr(llm_live, "llm_ping", ok_ping)
    r = api.get("/api/health/llm")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert "latency_ms" in r.json() and "error" not in r.json()

    monkeypatch.setattr(llm_live, "llm_ping", bad_ping)
    r = api.get("/api/health/llm")
    assert r.status_code == 503 and r.json()["ok"] is False
    assert "ReadTimeout" in r.json()["error"]
    assert "key" not in r.json().get("error", "").lower()


def test_resolve_llm_provider_defaults():
    """Each provider derives its default endpoint and model; overrides win."""
    # default (openai)
    endpoint, model, key, provider = resolve_llm()
    assert provider == "openai"
    assert endpoint == "https://api.openai.com/v1/chat/completions"
    assert model == "gpt-4o-mini"
    # gemini's OpenAI-compatible surface + explicit overrides
    s = llm_mod.get_settings()
    fields = ("llm_provider", "llm_model", "llm_base_url")
    old = {k: getattr(s, k) for k in fields}
    try:
        s.llm_provider = "gemini"
        endpoint, model, _, provider = resolve_llm()
        assert provider == "gemini"
        assert endpoint.endswith(
            "generativelanguage.googleapis.com/v1beta/openai/chat/completions")
        assert model == "gemini-2.5-flash"
        # explicit overrides beat provider defaults
        s.llm_base_url = "http://localhost:9999/v1"
        s.llm_model = "custom-model"
        endpoint, model, _, _ = resolve_llm()
        assert endpoint == "http://localhost:9999/v1/chat/completions"
        assert model == "custom-model"
    finally:
        for k, v in old.items():
            setattr(s, k, v)


def test_resolve_llm_rejects_unknown_provider():
    s = llm_mod.get_settings()
    old = s.llm_provider
    try:
        s.llm_provider = "not-a-provider"
        with pytest.raises(ValueError):
            resolve_llm()
    finally:
        s.llm_provider = old


def test_mcp_base_url_follows_port_env(monkeypatch):
    """Render injects PORT=10000; the default MCP base URL must follow it
    when MCP_BASE_URL is unset — otherwise the agent's /mcp self-calls
    hang trying 127.0.0.1:8000."""
    from app.core.config import _default_mcp_base_url
    monkeypatch.delenv("MCP_BASE_URL", raising=False)
    monkeypatch.setenv("PORT", "10000")
    assert _default_mcp_base_url() == "http://127.0.0.1:10000"
    monkeypatch.delenv("PORT", raising=False)
    assert _default_mcp_base_url() == "http://127.0.0.1:8000"


def test_chat_endpoint_requires_auth(api):
    res = api.post("/api/chat", json={"message": "hello"})
    assert res.status_code == 401


def test_chat_endpoint_streams_with_mocked_llm(api, session, monkeypatch):
    user = make_user(session, username="chat_user")

    # mock: first call → tool_call, second → final message
    outputs = iter([
        'TOOL_CALL: {"tool": "view_cart", "args": {}}',
        "Your cart is empty. What would you like?",
    ])

    async def fake_llm(system, prompt):
        return next(outputs)

    monkeypatch.setattr(chat_mod, "llm_complete", fake_llm)

    # also mock mcp_call to avoid needing the live MCP server in tests
    async def fake_mcp(token, tool, args):
        return {"items": [], "total_inr": 0.0, "cart_version": 0}

    monkeypatch.setattr(chat_mod, "mcp_call", fake_mcp)

    from app.core.security import create_access_token
    token = create_access_token(user.id)

    res = api.post(
        "/api/chat",
        json={"message": "what's in my cart?", "history": []},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200
    body = res.text
    assert "data: " in body
    events = [
        json.loads(line[6:]) for line in body.splitlines()
        if line.startswith("data: ") and "[DONE]" not in line
    ]
    types = [e["type"] for e in events]
    assert types == ["tool_call", "tool_result", "message"]
    assert events[0]["tool"] == "view_cart"
    assert events[2]["content"].startswith("Your cart is empty")
    assert body.rstrip().endswith("data: [DONE]")


def test_chat_tool_error_surfaces(api, session, monkeypatch):
    """A guardrail error from a tool must reach the LLM transcript and the
    stream marks ok=false — never silently swallowed."""
    user = make_user(session, username="chat_user2")
    outputs = iter([
        'TOOL_CALL: {"tool": "add_to_cart", "args": {"dish_dataset_id": "dish_0001"}}',
        "That dish failed the compliance check. Pick another?",
    ])

    async def fake_llm(system, prompt):
        return next(outputs)

    async def fake_mcp(token, tool, args):
        return {"error": {"code": "not_compliant", "message": "not allowed"}}

    monkeypatch.setattr(chat_mod, "llm_complete", fake_llm)
    monkeypatch.setattr(chat_mod, "mcp_call", fake_mcp)

    from app.core.security import create_access_token
    token = create_access_token(user.id)

    res = api.post(
        "/api/chat",
        json={"message": "add dish_0001", "history": []},
        headers={"Authorization": f"Bearer {token}"},
    )
    events = [
        json.loads(line[6:]) for line in res.text.splitlines()
        if line.startswith("data: ") and "[DONE]" not in line
    ]
    tool_results = [e for e in events if e["type"] == "tool_result"]
    assert tool_results[0]["ok"] is False
    assert tool_results[0]["result"]["error"]["code"] == "not_compliant"
