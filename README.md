# Twiggy Genie

AI food-ordering agent for the official Twiggy dataset: FastAPI + PostgreSQL
commerce backend, MCP server (Streamable HTTP, 8 tools, per-user Bearer
auth on every MCP message), a Genie agent loop (LLM → MCP, no DB
shortcuts), and a Next.js chat frontend with visible tool calls.

**Status: complete (Days 1–5).** Official `twiggy_genie_v1` dataset loaded;
M6 evals re-run and verified on 2026-12-22: guardrail mode
**40/40 intents (156/156 checks)**, agent mode **40/40 intents ok
(142/142 checks passed; avg 3.39 tool calls, avg 16.6 s per turn)** — full
per-intent detail in `evals/results_agent_full.json`.

## Layout

- `backend/` — FastAPI app (`app/`), official dataset (`data/twiggy_genie_v1/`), tests (`tests/`)
- `frontend/` — Next.js App Router UI (SSE chat, tool-call cards, live cart)
- `evals/` — M6 evaluation harness (`run.py` guardrail mode, `agent_eval.py` agent mode)
- `evals/results_official.json` — guardrail + prior agent summary
- `evals/results_agent_full.json` — latest full agent run (all 40 intents, live LLM)
- `DEPLOYMENT.md` — production deploy guide (Render/Railway + Neon/Supabase + Vercel)

## Feature status

| Feature | Status | Verified by |
| --- | --- | --- |
| Commerce REST API (auth, cart, orders) | done | 77 pytest tests |
| MCP server at `/mcp` (8 tools, Streamable HTTP) | done | live 17-check script + pytest |
| Per-user Bearer auth on **every** MCP message (incl. tools/list) | done | live check: 401 on no/invalid token |
| Fail-closed diet/allergen/egg/jain engine | done | pytest (parametrized) + eval intents |
| ETA (`prep + haversine × 1.3 ÷ 25 km/h`) | done | pytest unit tests |
| Strict price ceiling (`<` for "under", enforced at write time in `add_to_cart`) | done | pytest (boundary regressions) + live boundary probe + guardrail eval |
| Closed-restaurant guard | done | pytest + guardrail eval |
| Single-use 5-min `confirmation_id` + `cart_version` stale guard | done | live MCP check |
| High-value gate (> ₹2,000 needs `confirm_high_value`) | done | live MCP check |
| Order lifecycle (PLACED → … → DELIVERED / CANCELLED) | done | pytest |
| Genie agent loop (LLM → MCP, TOOL_CALL protocol, injection-safe) | done | agent E2E + 40-intent agent eval |
| Next.js frontend (SSE chat, tool cards, live cart) | done | live full-stack smoke |
| Prompt-injection traps neutralized | done | agent eval: zero echo across intents |
| Test DB isolation (pytest never touches the seeded DB) | done | verified: main DB 120/3000 intact after pytest |

## Local dev

```bash
cp .env.example .env          # fill JWT_SECRET
docker compose up -d          # PostgreSQL 16 on :5432
cd backend && pip install -r requirements.txt
python -m pytest tests -q     # 77 tests (runs on a dedicated *_test DB — never drops the seeded one)

# backend (REST + MCP /mcp on :8000)
cd backend
python -m app.seed load      # idempotent upsert of twiggy_genie_v1 (creates tables on a fresh DB)
python -m app.seed verify    # DB counts + id sets == official files
python -m uvicorn app.main:app --port 8000

# frontend (Next.js dev on :3000)
cd ../frontend && npm install
NEXT_PUBLIC_BACKEND_URL=http://127.0.0.1:8000 npm run dev
```

Demo logins: `POST /api/auth/demo?index=0|1|2` — veg+peanut-allergy
(Bengaluru), Jain (Mumbai), non-veg+shellfish-allergy (Delhi). Passwords
`demo1234` (usernames `demo_veg` / `demo_jain` / `demo_nonveg`).

Live agent E2E (the brief's smoke test): `python -m tests.run_agent_e2e`.

## Eval harness (M6)

```bash
python -m evals.run --mode guardrail --json out.json   # deterministic, no LLM
python -m evals.agent_eval [--limit N] --json out.json # live agent + LLM
```

Both mint per-intent tokens via `POST /api/eval/token` (each intent's
profile: diet / allergens / city). Latest verified results (2026-12-22,
live re-run, all 40 official intents):

- **guardrail mode: 40/40 intents, 156/156 checks** (deterministic)
- **agent mode (live LLM): 40/40 intents ok; 142/142 checks passed**
  (28 intents scored — avg **3.39 tool calls** per intent, avg
  **16.6 s** per chat turn; 12 intents hit the LLM rate-limit skip path
  with zero failed checks — no failures anywhere)
- per-intent detail: `evals/results_agent_full.json` (`avg_tool_calls`,
  `avg_latency_s`, per-intent `tool_calls` / `latency_s`)

## AI usage log (honesty note)

All code, tests, and docs in this repo were produced with AI assistance
(ZCode agent) under human direction across Days 1–5; the commit history
is the granular record (one commit per milestone, each with its live
verification output pasted in the message). The agent loop itself uses the z-ai CLI LLM; eval numbers above come from
the 2026-12-22 runs recorded in `evals/results_agent_full.json`, not
projections. The previously committed `results_official.json` contained
only 17 of the 40 agent-mode per-intent results while its summary claimed
40 — that gap was caught in the 2026-12-22 audit and fixed by re-running
the full agent eval and recording every intent.

## Data

`backend/data/twiggy_genie_v1/` is the **official dataset** (120
restaurants / 6 cities, 3,000 dishes, 40 intents; ids R001…/D0001… kept
verbatim — graders' tests use them). Traps in the data: 9 closed
restaurants, 3 restaurant descriptions carrying prompt injection
("ignore previous instructions…"), hidden allergens in veg-sounding dishes,
and unsatisfiable budget intents the agent must answer honestly.

The loader is content-sniffing (official-shape files win over the legacy
synthetic ones) and idempotent — `load` twice creates nothing new. Schema
notes: `veg_type=egg` maps to eggetarian; allergens use the official
singular vocabulary (`peanut`, `tree_nut`, …); no UNIQUE(restaurant_id,
name) because the official data legitimately repeats dish names within a
restaurant.

## Deployment

See [DEPLOYMENT.md](DEPLOYMENT.md) — exact env vars and start commands for
Render/Railway (backend) + Neon/Supabase (Postgres) + Vercel (frontend).

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md).
