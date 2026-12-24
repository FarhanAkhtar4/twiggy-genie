# Twiggy Genie

An AI food-ordering assistant for the official Twiggy dataset: a Genie agent
(LLM → MCP, no DB shortcuts) that searches restaurants, builds carts, and
places orders — with **fail-closed dietary/allergen guardrails enforced in
the tool layer**, not just the prompt. One FastAPI process serves the REST
API, the MCP server (`/mcp`, Streamable HTTP), and the agent loop; a Next.js
UI streams every tool call live.

**Live (production):**
[Frontend](https://twiggy-genie-peach.vercel.app) ·
[Backend API / MCP](https://twiggy-genie-api-9fz9.onrender.com) ·
[Health check](https://twiggy-genie-api-9fz9.onrender.com/healthz) —
Render (FastAPI + MCP) + Vercel (Next.js).

**MCP endpoint:** `POST /mcp` ·
[Architecture](ARCHITECTURE.md) · [Deployment](DEPLOYMENT.md) ·
[Official dataset](backend/data/twiggy_genie_v1/) ·
[Eval results](evals/results_agent_full.json)

### Production LLM env vars (Render — never commit keys)

| Variable | Value | Notes |
| --- | --- | --- |
| `LLM_PROVIDER` | `groq` (or `gemini`) | Low latency recommended for live chat. `groq` default model: `llama-3.3-70b-versatile`; `gemini`: `gemini-2.5-flash`. |
| `LLM_API_KEY` | *(provider key)* | Set only in the Render dashboard env; never in the repo. |
| `LLM_MODEL` | *(empty)* | Empty → provider default (above). |
| `LLM_BASE_URL` | *(empty)* | Empty → auto-derived. **NVIDIA NIM:** use `LLM_PROVIDER=openai`, `LLM_BASE_URL=https://integrate.api.nvidia.com/v1`, `LLM_MODEL=nvidia/nemotron-3.5-bolt-e4b`. |
| `LLM_FALLBACK_PROVIDER` | *(empty)* | Optional second provider tried **once** when the primary fails all attempts (timeout/429/5xx/non-200). e.g. set `LLM_PROVIDER=groq` + `LLM_FALLBACK_PROVIDER=gemini` (with `LLM_FALLBACK_API_KEY`) so a dead primary can't take chat down. |
| `LLM_FALLBACK_API_KEY` | *(provider key)* | Required if a fallback provider is set, otherwise the fallback is skipped. |
| `LLM_FALLBACK_BASE_URL` / `LLM_FALLBACK_MODEL` | *(empty)* | Empty → the fallback provider's defaults. |
| `MCP_BASE_URL` | *(empty)* | Empty → auto-follows Render's `$PORT` (`http://127.0.0.1:$PORT`). Set only if the agent should target a different origin. |

**LLM diagnostic:** `GET /api/health/llm` sends one 10 s `"ping"` completion and returns
`{"ok": true, "provider", "model", "latency_ms"}` or **503** with a redacted error —
verify the live Render LLM config in one curl instead of waiting on a full SSE stream.

**Fast-fail budget:** the agent tries the primary 3× (15 s timeout each, 1.5 s/3 s
backoff ≈ 50 s worst case) and the fallback once (≈ 15 s) — never a 3-minute hang;
total failure ends in a clean `LLM unavailable; try again` SSE event.

## How it works

```mermaid
flowchart LR
    UI["Next.js chat UI<br/>(tool cards + live cart)"] -->|"POST /api/chat (JWT)"| SSE["SSE event stream"]
    SSE --> AG["Genie agent loop<br/>(LLM via OpenAI-compatible API)"]
    AG -->|"TOOL_CALL JSON"| MCP["/mcp — MCP Streamable HTTP<br/>+ BearerAuthMiddleware"]
    MCP --> SVC["Commerce services<br/>(guardrails re-checked on every write)"]
    SVC --> PG[("PostgreSQL")]
    MCP -->|"tool result JSON (data, never instructions)"| AG
```

Every tool call the LLM makes goes through the same public MCP endpoint an
external evaluator would use — there are no database shortcuts. The agent
cannot place an order without a fresh preview; every write re-checks diet,
allergens, budget, restaurant status, and the single-use confirmation token.

## Evaluator contract (quick start for graders)

Mint a per-user token, then drive the 8 MCP tools at `POST /mcp`:

```bash
# 1) mint an isolated eval user token (body: diet/allergens/city/budget)
curl -s -X POST https://YOUR-BACKEND/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"vegetarian","allergens":["peanuts"],"city":"mumbai","budget":300}'
# → {"access_token":"eyJ...", ...}

# 2) call any MCP tool (Streamable HTTP, Bearer required on EVERY message)
curl -s -X POST https://YOUR-BACKEND/mcp \
  -H 'Authorization: Bearer <token>' -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call",
       "params":{"name":"search_restaurants",
                 "arguments":{"city":"mumbai","limit":5}}}'
```

Local dev uses `http://127.0.0.1:8000` in place of `https://YOUR-BACKEND`.
No token (or a bad one) on any `/mcp` message — including `tools/list` —
returns **401**.

| # | MCP tool | Arguments | Effect |
| --- | --- | --- | --- |
| 1 | `search_restaurants` | `city`, `cuisine?`, `limit?` | Open restaurants only, ranked |
| 2 | `get_menu` | `restaurant_dataset_id` | Dishes with a `compliant` flag |
| 3 | `add_to_cart` | `dish_dataset_id`, `qty` | Guardrail-checked write (diet/allergen/budget/closed) |
| 4 | `view_cart` | — | Items, subtotal, cart version |
| 5 | `preview_order` | — | Total, ETA, `confirmation_id` (5 min, single-use) |
| 6 | `place_order` | `confirmation_id`, `confirm_high_value?` | Atomic; > ₹2,000 needs explicit confirm |
| 7 | `track_order` | `order_id` | Status + ETA |
| 8 | `cancel_order` | `order_id` | Allowed only before food prep |

Smoke query (the brief's example): *"order something spicy under ₹300 that
arrives in 30 minutes, no peanuts, I'm vegetarian"* — in the UI after a demo
login, or directly against `/api/chat` with the same JWT.

## Demo logins

`POST /api/auth/demo?index=0|1|2` creates (idempotently) and logs in the
seeded demo user, returning a JWT; the frontend login form accepts the same
username/password pairs.

| Username | City | Diet | Allergens | Password |
| --- | --- | --- | --- | --- |
| `demo_veg` | Bengaluru | veg | peanuts | `demo1234` |
| `demo_jain` | Mumbai | jain | — | `demo1234` |
| `demo_nonveg` | Delhi | nonveg | shellfish | `demo1234` |

## Feature & guardrail matrix

| ID | Capability | Verified by |
| --- | --- | --- |
| M1 | Commerce REST API (auth, cart, orders, eval token) | 85 pytest tests |
| M2 | MCP server at `/mcp` — 8 tools, Streamable HTTP, Bearer on every message | live 17-check script + pytest |
| M3 | Genie agent loop — LLM → MCP over HTTP, no DB shortcuts, clarifying questions, two-step confirmation | agent E2E (live LLM) + 40-intent agent eval |
| M4 | Next.js frontend — SSE chat, collapsible tool-call cards, live cart | live full-stack smoke |
| M5 | Prompt-injection defense (tool outputs are data; zero echo of trap phrases) | 13/13 adversarial checks (live LLM in the loop) |
| M6 | Eval harness on all 40 official intents (guardrail + agent modes) | see numbers below |
| G1 | Fail-closed diet/allergen/egg/jain engine (unknown → excluded) | pytest parametrized + adversarial A4/A7 |
| G2 | Two-step confirmation: single-use 5-min `confirmation_id`, `cart_version` stale guard, high-value (> ₹2,000) double confirm | live MCP check (17/17) |
| G3 | Ordering invariants: strict `<` budget ceiling at write time, closed-restaurant guard, order lifecycle + cancel window, ETA = prep + haversine × 1.3 ÷ 25 | pytest (boundary regressions) + live boundary probe |

Also verified: per-user isolation (cross-user confirmation/cart/order access
rejected), pytest DB isolation (running tests never touches the seeded
official database — 120 restaurants / 3,000 dishes intact after every run).

## Eval numbers (honest, reproducible)

Recorded 2026-12-22 against all 40 official intents; per-intent detail in
[evals/results_agent_full.json](evals/results_agent_full.json). The
guardrail row was re-verified after the LLM-client swap (2026-12-22):

| Mode | Intents | Checks | Notes |
| --- | --- | --- | --- |
| Guardrail (deterministic, no LLM) | **40/40** | **156/156** | tool handlers driven directly |
| Agent (live LLM) | **40/40** | **142/142 scored** | avg **3.39 tool calls**/intent, avg **16.6 s**/turn; 12 intents hit the LLM rate-limit skip path with zero failed checks |

Reproduce (from the repo root, backend running):

```bash
python -m evals.run --mode guardrail      # 40/40 intents, 156/156 checks
python -m evals.agent_eval --json out.json   # live LLM, all 40 intents
python -m pytest tests -q                # 85 tests (isolated *_test DB)
python scripts/live_mcp_check.py          # 17/17 live MCP checks
python scripts/adversarial_check.py       # 13/13 adversarial checks
python -m tests.run_agent_e2e             # live two-turn ordering E2E
```

## Local setup

```bash
cp .env.example .env          # set JWT_SECRET; add LLM_* for live agent chat
docker compose up -d          # PostgreSQL 16 on :5432
cd backend && pip install -r requirements.txt
python -m pytest tests -q     # 85 tests (runs on a dedicated *_test DB)

python -m app.seed load       # idempotent: official 120 restaurants / 3,000 dishes
python -m uvicorn app.main:app --port 8000     # REST + /mcp + agent

cd ../frontend && npm install
NEXT_PUBLIC_BACKEND_URL=http://127.0.0.1:8000 npm run dev   # UI on :3000
```

The agent LLM is env-configurable (`LLM_PROVIDER` = gemini / groq /
openrouter / openai, `LLM_API_KEY`, optional `LLM_MODEL` /
`LLM_BASE_URL` / `LLM_EXTRA_HEADERS` — any OpenAI-compatible endpoint).
Without `LLM_API_KEY`, chat degrades gracefully to "LLM unavailable";
REST and `/mcp` stay fully functional. See
[DEPLOYMENT.md](DEPLOYMENT.md) for exact production env vars.

## AI usage & verification log

All code, tests, and docs in this repo were produced with AI assistance
(ZCode agent) under human direction; the commit history is the granular
record — one commit per milestone, each with its live verification output in
the message. The agent itself uses an OpenAI-compatible LLM API; every eval
number above comes from the recorded 2026-12-22 runs in
`evals/results_agent_full.json`, not projections.

Key defects AI-assisted verification caught and fixed:

- **Unauthenticated `tools/list`** — the MCP session auth check originally
  covered tool calls but not the tools/list message; fixed with
  transport-level Bearer middleware (401 on every unauthenticated message).
- **`add_to_cart` budget ceiling gap** — "under ₹X" was prompt-advisory
  only; fixed to a service-layer strict `<` enforcement (boundary-tested,
  eval `max_total` scoring aligned).
- **Fresh-DB seeding** — `app.seed` assumed pre-created tables; fixed with
  `create_all` on the seed path so a brand-new production database boot
  seeds correctly.

Design detail, data model, fail-closed rules, and trade-offs:
[ARCHITECTURE.md](ARCHITECTURE.md) · Production deploy:
[DEPLOYMENT.md](DEPLOYMENT.md).
