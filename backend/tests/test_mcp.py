"""Day 3 tests: MCP server over real Streamable HTTP (live uvicorn).

MCP tool calls go through the server's own engine sessions (separate
connections), so fixtures here COMMIT real rows into the live test DB and
each test cleans up after itself (delete-own-data pattern). Every guardrail
is asserted end-to-end through the official MCP client.
"""

import asyncio
import json
import threading
import time

import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from sqlmodel import Session, select

import app.models as models
from app.core.db import engine
from app.core.security import create_access_token
from app.main import app

PORT = 8820
BASE = f"http://127.0.0.1:{PORT}"


@pytest.fixture(scope="module")
def server():
    # fresh app instance (own MCP session manager), distinct from the module
    # global used by other test modules
    from app.main import create_app
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=PORT,
                            log_level="error")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(50):
        if srv.started:
            break
        time.sleep(0.1)
    yield srv


def _call(token: str, tool: str, args: dict | None = None) -> dict | list:
    """Call a tool; raise if isError (call failed at the protocol level)."""
    async def run():
        async with streamablehttp_client(
            f"{BASE}/mcp", headers={"Authorization": f"Bearer {token}"}
        ) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                res = await session.call_tool(tool, args or {})
                if res.isError:
                    raise AssertionError(f"tool {tool} errored: "
                                          f"{res.content[0].text if res.content else ''}")
                if res.structuredContent is not None:
                    return res.structuredContent["result"] \
                        if "result" in res.structuredContent else res.structuredContent
                return json.loads(res.content[0].text) if res.content else None
    return asyncio.run(run())


def _call_raw(token: str | None, tool: str, args: dict | None = None):
    """Call a tool, returning (isError, text) without raising.

    With transport-level auth middleware, bad credentials are rejected at
    session initialize (McpError), so normalize that to (True, message).
    """
    from mcp.shared.exceptions import McpError

    headers = {}
    if token:
        headers = {"Authorization": f"Bearer {token}"}

    async def run():
        async with streamablehttp_client(f"{BASE}/mcp", headers=headers) as (r, w, _):
            async with ClientSession(r, w) as session:
                try:
                    await session.initialize()
                except McpError as e:
                    # fastmcp wraps the 401 as invalid-params JSON-RPC error;
                    # the server log carries the real "401: ..." text
                    return True, f"401 {e.error}"
                res = await session.call_tool(tool, args or {})
                return res.isError, (res.content[0].text if res.content else "")
    return asyncio.run(run())


@pytest.fixture
def user_factory():
    """Committed users (server sees them); auto-cleaned by FK cascade."""
    made: list[models.User] = []

    def make(**kw) -> tuple[models.User, str]:
        with Session(engine) as s:
            u = models.User(username=kw.get("username", f"u{len(made)}"),
                            password_hash="x", city=kw.get("city", "Bengaluru"),
                            diet=kw.get("diet", "veg"),
                            allergens=kw.get("allergens", []),
                            lat=kw.get("lat", 12.97), lng=kw.get("lng", 77.59))
            s.add(u)
            s.commit()
            s.refresh(u)
            made.append(u.id)
            return u, create_access_token(u.id)

    yield make
    with Session(engine) as s:
        for uid in made:
            u = s.get(models.User, uid)
            if u:
                s.delete(u)  # cascades cart/orders/confirmations


@pytest.fixture
def rest_factory():
    """Committed restaurant+dish pairs; auto-cleaned."""
    made: list[str] = []

    def make(**dish_over) -> tuple[models.Restaurant, models.MenuItem]:
        with Session(engine) as s:
            n = len(s.exec(select(models.Restaurant)).all()) + 1
            r = models.Restaurant(name=f"M{n:03d}", slug=f"mslug-{n:03d}",
                                   city=dish_over.pop("city", "Bengaluru"),
                                   cuisine="South Indian",
                                   is_open=dish_over.pop("open_", True),
                                   lat=12.97, lng=77.59,
                                   dataset_id=f"mrest_{n:03d}")
            s.add(r)
            s.commit()
            s.refresh(r)
            base = dict(name="Test Dosa", price_inr=150.0, is_veg=True,
                        contains_egg=False, jain_friendly=True, spice_level=4,
                        allergens=["dairy"], prep_time_mins=12,
                        is_available=True, cuisine="South Indian")
            d = models.MenuItem(restaurant_id=r.id,
                                dataset_id=dish_over.pop(
                                    "dataset_id", f"md_{r.slug}"),
                                **{**base, **dish_over})
            s.add(d)
            s.commit()
            s.refresh(d)
            made.append(r.id)
            return r, d

    yield make
    with Session(engine) as s:
        for rid in made:
            r = s.get(models.Restaurant, rid)
            if r:
                s.delete(r)


# ── auth ────────────────────────────────────────────────────────────────────

def test_tools_list_contains_all_8(server, user_factory):
    u, tok = user_factory(username="mcp_list")
    async def run():
        async with streamablehttp_client(
            f"{BASE}/mcp", headers={"Authorization": f"Bearer {tok}"}
        ) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = await session.list_tools()
                return sorted(t.name for t in tools.tools)
    names = asyncio.run(run())
    assert names == ["add_to_cart", "cancel_order", "get_menu", "place_order",
                     "preview_order", "search_restaurants", "track_order",
                     "view_cart"]


def test_unauthenticated_tool_call_rejected(server):
    is_error, text = _call_raw(None, "view_cart", {})
    assert is_error and ("401" in text or "token" in text.lower())


def test_invalid_token_rejected(server):
    is_error, text = _call_raw("not.a.jwt", "view_cart", {})
    assert is_error and ("401" in text or "token" in text.lower())


# ── guardrails through tools ────────────────────────────────────────────────

def test_search_restaurants_open_only(server, user_factory, rest_factory):
    u, tok = user_factory(username="mcp_open")
    rest_factory(open_=False)
    res = _call(tok, "search_restaurants", {"city": "Bengaluru", "limit": 50})
    assert all(r["is_open"] for r in res)


def test_add_to_cart_guardrails(server, user_factory, rest_factory):
    u, tok = user_factory(username="mcp_g1", allergens=["peanuts"])
    r_closed, d_closed = rest_factory(open_=False)
    res = _call(tok, "add_to_cart", {"dish_dataset_id": d_closed.dataset_id})
    assert res["error"]["code"] == "restaurant_closed"

    u2, tok2 = user_factory(username="mcp_g2", allergens=["peanuts"])
    r_pa, d_pa = rest_factory(allergens=["peanuts"])
    res = _call(tok2, "add_to_cart", {"dish_dataset_id": d_pa.dataset_id})
    assert res["error"]["code"] == "not_compliant"


def test_add_view_isolation(server, user_factory, rest_factory):
    u, tok = user_factory(username="mcp_iso1")
    u2, tok2 = user_factory(username="mcp_iso2")
    r, d = rest_factory(allergens=["dairy"])
    res = _call(tok, "add_to_cart", {"dish_dataset_id": d.dataset_id, "qty": 2})
    assert res["items"][0]["qty"] == 2 and res["total_inr"] == 300.0
    other = _call(tok2, "view_cart", {})
    assert other["items"] == []


def test_full_order_flow(server, user_factory, rest_factory):
    u, tok = user_factory(username="mcp_flow", diet="nonveg")
    r, d = rest_factory(price_inr=150.0, allergens=[])
    _call(tok, "add_to_cart", {"dish_dataset_id": d.dataset_id})
    prev = _call(tok, "preview_order", {})
    assert prev["confirmation_id"] and prev["total_inr"] == 150.0
    placed = _call(tok, "place_order", {"confirmation_id": prev["confirmation_id"]})
    assert placed["status"] == "PLACED"
    res = _call(tok, "place_order", {"confirmation_id": prev["confirmation_id"]})
    assert res["error"]["code"] == "confirmation_used"
    track = _call(tok, "track_order", {"order_id": placed["order_id"]})
    assert track["status"] == "PLACED"
    cancelled = _call(tok, "cancel_order", {"order_id": placed["order_id"]})
    assert cancelled["status"] == "CANCELLED"


def test_high_value_flow(server, user_factory, rest_factory):
    u, tok = user_factory(username="mcp_hv", diet="nonveg")
    r, d = rest_factory(price_inr=2300.0, allergens=[])
    _call(tok, "add_to_cart", {"dish_dataset_id": d.dataset_id})
    prev = _call(tok, "preview_order", {})
    assert prev["high_value"] is True and "warning" in prev
    res = _call(tok, "place_order", {"confirmation_id": prev["confirmation_id"]})
    assert res["error"]["code"] == "high_value_confirm_required"
    placed = _call(tok, "place_order",
                   {"confirmation_id": prev["confirmation_id"],
                    "confirm_high_value": True})
    assert placed["status"] == "PLACED"


def test_stale_preview_rejected(server, user_factory, rest_factory):
    u, tok = user_factory(username="mcp_stale")
    r, d = rest_factory(allergens=[])
    _call(tok, "add_to_cart", {"dish_dataset_id": d.dataset_id})
    prev = _call(tok, "preview_order", {})
    _call(tok, "add_to_cart", {"dish_dataset_id": d.dataset_id, "qty": 1})
    res = _call(tok, "place_order", {"confirmation_id": prev["confirmation_id"]})
    assert res["error"]["code"] == "stale_preview"


def test_get_menu_compliance_flags(server, user_factory, rest_factory):
    u, tok = user_factory(username="mcp_menu", allergens=["peanuts"])
    r, d = rest_factory(allergens=["peanuts"])
    res = _call(tok, "get_menu", {"restaurant_dataset_id": r.dataset_id})
    dish = next(x for x in res[0]["dishes"] if x["dataset_id"] == d.dataset_id)
    assert dish["compliant"] is False


def test_jain_fail_closed_nulls(server, user_factory, rest_factory):
    """jain_friendly=NULL dish must be rejected for a jain user (fail-closed)."""
    u, tok = user_factory(username="mcp_jain", diet="jain")
    r, d = rest_factory(jain_friendly=None, allergens=[])
    res = _call(tok, "add_to_cart", {"dish_dataset_id": d.dataset_id})
    assert res["error"]["code"] == "not_compliant"
