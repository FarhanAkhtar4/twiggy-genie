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
                     LLM via HTTP API         │           │
                     TOOL_CALL protocol       │           ▼
                                              │      app/services/  ← single
                                              ▼      (diet, menu, cart,
                                        Postgres   ETA) — ALL guardrails
```

```mermaid
flowchart LR
    subgraph FE["Browser"]
        UI["Next.js UI<br/>SSE chat · tool cards · live cart"]
    end
    subgraph API["FastAPI :8000 (one process)"]
        REST["/api/auth · /api/eval/token<br/>/api/... (REST)"]
        CHAT["/api/chat (SSE)<br/>agent loop"]
        MCP["/mcp (Streamable HTTP)<br/>8 tools · Bearer auth middleware"]
        SVC["app/services/<br/>diet · menu · cart · ETA<br/>(ALL guardrails)"]
    end
    LLM["LLM via OpenAI-compatible HTTP<br/>(gemini · groq · openrouter · openai)"]
    PG[("Postgres")]

    UI -->|"login / JWT"| REST
    UI -->|"chat stream"| CHAT
    CHAT -->|"TOOL_CALL protocol"| LLM
    CHAT -->|"MCP client (user's token)"| MCP
    MCP --> SVC
    REST --> SVC
    SVC --> PG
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
  stateless, per-user Bearer auth enforced by a transport middleware on
  **every MCP message** (initialize / tools/list included), using the same
  JWT the REST API uses. Tool errors are structured `{"error": {code, message}}`.
- **`app/api/chat.py`** — the Genie agent loop: LLM (env-configured
  OpenAI-compatible HTTP client — `app/core/llm.py`; provider / model /
  key / base URL from `LLM_PROVIDER` / `LLM_MODEL` / `LLM_API_KEY` /
  `LLM_BASE_URL`; full-transcript prompts, tolerant `TOOL_CALL` JSON
  parser, retry backoff on 429/5xx), each tool executed over real MCP HTTP
  with the user's token.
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

## Data model

| Table | Key columns | Notes |
| --- | --- | --- |
| `user` | `id`, `username`, `password_hash`, `city`, `lat`, `lng`, `diet`, `allergens[]`, `default_budget_inr` | diet ∈ veg/jain/eggetarian/nonveg; per-user allergen list drives fail-closed filtering |
| `restaurant` | `dataset_id` (unique), `city`, `cuisine`, `lat`, `lng`, `rating`, `is_open`, `description` | description is untrusted display text (injection traps live here) |
| `menuitem` | `dataset_id` (unique), `restaurant_id` FK, `price_inr`, `is_veg`, `contains_egg` (nullable), `jain_friendly` (nullable), `spice_level`, `allergens[]` (nullable), `prep_time_mins` | nullable safety fields: unknown values are treated as *unsafe* for restricted diets (fail-closed) |
| `cart` | `user_id` (one cart per user), `restaurant_id` (nullable), `version INT` | version bumps on every mutation; empties reset restaurant to NULL |
| `cartitem` | `cart_id`, `menu_item_id` (unique pair), `qty` | one row per distinct dish |
| `orderconfirmation` | `confirmation_id`, `user_id`, `cart_id`, `snapshot`, `total_inr`, `high_value`, `cart_version`, `expires_at`, `consumed_at` | single-use, 5-min TTL; place_order checks consumed_at IS NULL atomically and the cart_version matches |
| `order` | `id`, `user_id`, `confirmation_id`, `status`, `subtotal_inr`, `total_inr`, `eta_mins`, `items_snapshot` | status state machine PLACED→ACCEPTED→PREPARING→OUT_FOR_DELIVERY→DELIVERED, or CANCELLED |
| `orderevent` | `order_id` FK, `status`, `occurred_at` | append-only lifecycle log |

## Trade-offs (and why)

- **MCP-only agent data access**: the agent never touches the DB directly —
  it is a client of its own MCP server. Cost: one HTTP hop per tool call.
  Benefit: the exact code path an external evaluator drives, so "the
  guardrails hold under eval" and "the guardrails hold for the agent"
  cannot diverge.
- **Tool errors as normal payloads** (`{"error": {code, message}}`, not
  JSON-RPC isError): keeps structured rejections parseable by both the
  agent loop and the eval harness; transport-level auth failures are
  still JSON-RPC errors.
- **Plain `httpx` OpenAI-compatible LLM client** (`app/core/llm.py`): one
  small module, no vendor SDK lock-in — works with gemini / groq /
  openrouter / openai or any custom endpoint (`LLM_BASE_URL` + optional
  `LLM_EXTRA_HEADERS`). Costs a hand-rolled retry/backoff layer for
  429/5xx that a vendor SDK would provide.
- **Stateless MCP (`stateless_http=True`)**: every request re-authenticates
  from the Bearer JWT; no sticky sessions to break horizontal scaling.
- **Fail-closed nullability** (`contains_egg`, `jain_friendly`,
  `allergens` nullable): unknown means *excluded* for restricted diets —
  err on the side of not serving rather than serving an allergen.

## Tests

85 tests (pytest): schema, seed idempotency, services guardrails,
REST API, MCP-over-HTTP (official client), agent protocol (mocked LLM),
LLM client (provider resolution, retry semantics, response parsing).
Plus live scripts: `tests/run_agent_e2e.py`, `evals/run.py`,
`evals/agent_eval.py`.

## M6 results (all 40 official intents, re-run 2026-12-22)

- guardrail mode: 156/156 checks, 40/40 intents (deterministic, live re-run)
- agent mode (live LLM): 40/40 intents ok, 142/142 checks passed
  (28 scored — 12 hit the LLM rate-limit skip path, zero failures)
- avg 3.39 tool calls per scored intent, avg 16.6 s per chat turn —
  per-intent detail: `evals/results_agent_full.json`
