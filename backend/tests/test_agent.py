"""Day 4 tests: agent protocol logic + /api/chat endpoint (mocked LLM).

The live two-turn LLM E2E is tests/run_agent_e2e.py (explicit, slow, real
z-ai CLI). Here we test the deterministic parts: tool-call parsing
tolerance, system prompt injection defenses, SSE event shape, auth.
"""

import asyncio
import json

import pytest

import app.api.chat as chat_mod
from app.api.chat import (
    SYSTEM_PROMPT,
    _history_to_prompt,
    llm_complete,
    parse_tool_call,
)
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


def test_llm_complete_retries(monkeypatch):
    """llm_complete must retry on failure and return "" after exhaustion."""
    calls = {"n": 0}

    async def fake_exec(*args, **kw):
        calls["n"] += 1

    class FakeProc:
        async def wait(self):
            return None

    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(chat_mod.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(chat_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(chat_mod.Path, "read_text", lambda self: "not json")
    got = asyncio.run(llm_complete("sys", "prompt", retries=2, backoff_s=0))
    assert got == "" and calls["n"] == 2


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
