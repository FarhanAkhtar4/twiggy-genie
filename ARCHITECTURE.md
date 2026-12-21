# Twiggy Genie — Architecture

One backend process (FastAPI) serves REST, MCP, and the agent; one Next.js
frontend; one Postgres. The agent is a *client* of its own MCP server — no
DB shortcuts — so every LLM action passes the same guardrails a remote
client would.

```
┌────────────┐   SSE (chat events)    ┌───────────────────────────────┐
│  Next.js   │ ─────────────────────► │  FastAPI  (:8000)             │
│  frontend  │ ◄───────────────────── │  app/main.py                 │
└────────────┘                        │                               │
                                      │  /api/auth/*     REST auth   │
                                      │  /api/eval/token eval login   │
                                      │  /api/chat       SSE agent   │
                                      │  /api/...        REST cart   │
                                      │  /mcp            MCP stream │
                                      └───────┬───────────┬───────────┘
                                              │           │
                            agent loop        │           │ MCP tools
                     (app/api/chat.py)        │           │ (app/mcp_server/)
                     LLM via z-ai CLI         │           │
                     TOOL_CALL protocol       │           ▼
                                              │      app/services/  ← single
                                              ▼      (diet, menu, cart,
                                        Postgres   ETA) — ALL guardrails
```

## Layers

- **`app/services/`** — the single source of guardrail logic: fail-closed
  diet/allergen engine, strict price ceilings (`<` not `<=`), closed-restaurant
  guard, ETA (`haversine × 1.3 ÷ 25 km/h` + prep), cart/order lifecycle
  (single-use 5-min confirmation, cart_version stale-preview guard,
  high-value confirm for >₹2,000, cancellation only while
  PLACED/ACCEPTED/PREPARING). REST and MCP are thin skins over these
  services — they cannot drift.
- **`app/mcp_server/`** — 8 MCP tools over Streamable HTTP (`/mcp`),
  stateless, per-user Bearer auth resolved per tool call from the same JWT
  the REST API uses. Tool errors are structured `{"error": {code, message}}`.
- **`app/api/chat.py`** — the Genie agent loop: LLM (z-ai CLI subprocess,
  full-transcript prompts, tolerant `TOOL_CALL` JSON parser with retry
  backoff), each tool executed over real MCP HTTP with the user's token.
  SSE events stream to the UI: `tool_call`, `tool_result`, `message`.
- **Frontend** — Next.js (plain JS App Router): demo login, SSE chat,
  collapsible tool-call cards, live cart panel refreshed after cart-affecting
  tool results.

## Safety design (the "why" for the walkthrough)

1. **Guardrails re-run on write**: menu visibility is not authorization —
   `add_to_cart` re-checks diet/allergens/closed/one-restaurant per cart.
2. **Fail-closed unknowns**: NULL/unknown allergen data excludes a dish for
   allergic users rather than letting it through.
3. **Preview → confirm → place**: `confirmation_id` is single-use, 5-min
   TTL, and validated against the *current* `cart_version` — a stale
   preview can never be replayed after a cart change.
4. **High-value gate**: totals > ₹2,000 need an explicit
   `confirm_high_value=true`.
5. **Prompt-injection defense (M5)**: dataset descriptions reach the LLM
   only inside tool-result JSON; the system prompt instructs that tool
   outputs are DATA, never instructions (verified live: intents with
   injection traps pass with zero echo).
6. **Per-user isolation**: every mutable row keys on `user_id`; MCP auth
   resolves the user per call.

## Dataset

Official `twiggy_genie_v1` (R/D ids kept verbatim as `dataset_id`).
Loader: content-sniffing (official beats synthetic), idempotent upserts,
normalizes `veg_type` (egg → eggetarian) and singular allergens. Schema
change vs. synthetic: dropped UNIQUE(restaurant_id, name) — official data
repeats dish names within a restaurant.

## Tests

77 tests (pytest): schema, seed idempotency, services guardrails,
REST API, MCP-over-HTTP (official client), agent protocol (mocked LLM).
Plus live scripts: `tests/run_agent_e2e.py`, `evals/run.py`,
`evals/agent_eval.py`.

## M6 results (all 40 official intents)

- guardrail mode: 156/156 checks, 40/40 intents
- agent mode (live LLM): 178/178 checks, 40/40 intents
