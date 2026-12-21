# Twiggy Genie

AI food-ordering agent for the official Twiggy dataset: FastAPI + PostgreSQL
commerce backend, MCP server (Streamable HTTP, 8 tools, per-user Bearer
auth), a Genie agent loop (LLM → MCP, no DB shortcuts), and a Next.js chat
frontend with visible tool calls.

**Status: complete (Days 1–5).** Official `twiggy_genie_v1` dataset loaded;
M6 evals pass: guardrail mode **40/40 intents (156/156 checks)**, agent mode
**40/40 intents (178/178 checks)**.

## Layout

- `backend/` — FastAPI app (`app/`), official dataset (`data/twiggy_genie_v1/`), tests (`tests/`)
- `frontend/` — Next.js App Router UI (SSE chat, tool-call cards, live cart)
- `evals/` — M6 evaluation harness (`run.py` guardrail mode, `agent_eval.py` agent mode)
- `evals/results_official.json` — final consolidated results

## Local dev

```bash
cp .env.example .env          # fill JWT_SECRET
docker compose up -d          # PostgreSQL 16 on :5432
cd backend && pip install -r requirements.txt
python -m pytest tests -q     # 77 tests: schema, seed, services, MCP, agent

# backend (REST + MCP /mcp on :8000)
cd backend
python -m app.seed load      # idempotent upsert of twiggy_genie_v1
python -m app.seed verify    # DB counts + id sets == official files
python -m uvicorn app.main:app --port 8000

# frontend (Next.js dev on :3000)
cd ../frontend && npm install
NEXT_PUBLIC_BACKEND_URL=http://127.0.0.1:8000 npm run dev
```

Demo logins: `POST /api/auth/demo?index=0|1|2` — veg+peanut-allergy
(Bengaluru), Jain (Mumbai), non-veg+shellfish-allergy (Delhi).

Live agent E2E (the brief's smoke test): `python -m tests.run_agent_e2e`.

## Eval harness (M6)

```bash
python -m evals.run --mode guardrail --json out.json   # deterministic, no LLM
python -m evals.agent_eval [--limit N] --json out.json # live agent + LLM
```

Both mint per-intent tokens via `POST /api/eval/token` (each intent's
profile: diet / allergens / city). Results: guardrail 156/156 checks, agent
178/178 checks across all 40 official intents (see
`evals/results_official.json`).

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

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md).
