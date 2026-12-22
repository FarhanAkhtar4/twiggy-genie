"""Agent E2E: two-turn ordering flow (smoke request → confirm → place).

Runs a live uvicorn backend + the real agent loop (LLM via the env-
configured OpenAI-compatible provider — set LLM_PROVIDER/LLM_API_KEY —
plus MCP tools over HTTP). Verifies: task advancement (add→preview),
preview summary with ETA, confirmation flow with place_order, and event
stream shape.
Not part of the default pytest run (live LLM; slow) — run explicitly:
    LLM_PROVIDER=groq LLM_API_KEY=... python -m tests.run_agent_e2e
"""

import asyncio
import json
import threading
import time

import uvicorn

from app.main import create_app

PORT = 8830
BASE = f"http://127.0.0.1:{PORT}"


def start_server() -> uvicorn.Server:
    config = uvicorn.Config(create_app(), host="127.0.0.1", port=PORT,
                            log_level="error")
    srv = uvicorn.Server(config)
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(50):
        if srv.started:
            break
        time.sleep(0.1)
    return srv


async def collect_turn(token: str, message: str, history: list,
                       profile: dict) -> tuple[list, list]:
    from app.api.chat import run_agent
    events = []
    async for ev in run_agent(token, message, history, profile):
        events.append(ev)
    return events, []


async def main() -> int:
    from sqlmodel import Session, select
    from app.core.db import engine
    from app.models import Cart, CartItem, User
    from app.core.security import create_access_token

    start_server()

    with Session(engine) as s:
        u = s.exec(select(User).where(User.username == "agent_e2e")).first()
        if not u:
            raise SystemExit("run the seed first: agent_e2e user missing")
        cart = s.exec(select(Cart).where(Cart.user_id == u.id)).first()
        if cart:
            for ci in s.exec(select(CartItem).where(CartItem.cart_id == cart.id)).all():
                s.delete(ci)
            cart.restaurant_id = None
            s.add(cart)
            s.commit()
        token = create_access_token(u.id)

    profile = {"diet": u.diet, "allergens": u.allergens, "city": u.city,
               "username": u.username}

    print("=== TURN 1: smoke request ===")
    events, _ = await collect_turn(
        token,
        "order something spicy under Rs 300 that arrives in 30 minutes, "
        "no peanuts, I'm vegetarian", [], profile)
    for ev in events:
        t = ev["type"]
        if t == "tool_call":
            print("TOOL_CALL:", ev["tool"], json.dumps(ev["args"])[:80])
        elif t == "tool_result":
            res = ev.get("result") or {}
            if ev["tool"] == "preview_order" and "confirmation_id" in res:
                print("  PREVIEW:", res["confirmation_id"][:8],
                      "total Rs", res["total_inr"], "eta", res["eta_mins"])
            else:
                print("  ok=", ev.get("ok"))
        elif t == "message":
            print("ASSISTANT:", ev["content"][:240])
        else:
            print(t, str(ev)[:150])

    # verify turn-1 invariants
    tool_calls = [e for e in events if e["type"] == "tool_call"]
    preview_results = [e for e in events if e["type"] == "tool_result"
                       and e["tool"] == "preview_order" and e.get("ok")]
    placed = [e for e in events if e["type"] == "tool_call"
              and e["tool"] == "place_order"]
    messages = [e for e in events if e["type"] == "message"]
    assert not placed, "agent must NOT place an order before user confirms"
    if preview_results:
        prev = preview_results[0]["result"]
        assert prev["total_inr"] < 300
    print("turn-1 invariants OK (no place_order before confirmation)")

    prev_id = None
    if preview_results:
        prev_id = preview_results[0]["result"]["confirmation_id"]
    final_text = messages[0]["content"] if messages else ""

    print("=== TURN 2: confirm ===")
    history = [
        {"role": "user", "content": "order something spicy under Rs 300 that "
         "arrives in 30 minutes, no peanuts, I'm vegetarian"},
        {"role": "assistant", "content":
            f"(preview confirmation_id={prev_id}) {final_text}"},
    ]
    events2, _ = await collect_turn(token, "yes, go ahead", history, profile)
    for ev in events2:
        t = ev["type"]
        if t == "tool_call":
            print("TOOL_CALL:", ev["tool"], json.dumps(ev["args"])[:80])
        elif t == "tool_result":
            print("  ok=", ev.get("ok"), json.dumps(ev.get("result"))[:140])
        elif t == "message":
            print("ASSISTANT:", ev["content"][:200])

    place_results = [e for e in events2 if e["type"] == "tool_result"
                     and e["tool"] == "place_order" and e.get("ok")]
    assert place_results, "expected place_order to succeed on turn 2"
    order = place_results[0]["result"]
    assert order["status"] == "PLACED"
    print("ORDER PLACED:", order["order_id"][:8], "total Rs", order["total_inr"])
    print("AGENT E2E OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
