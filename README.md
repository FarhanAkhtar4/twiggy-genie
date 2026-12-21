# Twiggy Genie

AI food-ordering agent for the Twiggy dataset: FastAPI + PostgreSQL commerce
backend, MCP server (Streamable HTTP, 8 tools, per-user Bearer auth), and a
Next.js chat frontend with visible tool calls.

**Status: Day 4 — commerce API, MCP server, agent + frontend complete.**
Eval harness and deploy notes land on Day 5.

## Layout

- `backend/` — FastAPI app (`app/`), dataset (`data/`), tests (`tests/`)
- `frontend/` — Next.js App Router UI (SSE chat, tool-call cards, live cart)
- `evals/` — M6 evaluation harness (Day 5)

## Local dev

```bash
cp .env.example .env          # fill JWT_SECRET (and LLM key when agent lands)
docker compose up -d          # PostgreSQL 16 on :5432
cd backend && pip install -r requirements.txt
python -m pytest tests -v     # 77 tests: schema, seed, services, MCP, agent

# backend (REST + MCP /mcp on :8000)
cd backend
python -m app.seed generate && python -m app.seed load
python -m uvicorn app.main:app --port 8000

# frontend (Next.js dev on :3000)
cd ../frontend && npm install
NEXT_PUBLIC_BACKEND_URL=http://127.0.0.1:8000 npm run dev
```

Demo logins: `POST /api/auth/demo?index=0|1|2` — veg+peanut-allergy
(Bengaluru), Jain (Mumbai), non-veg+shellfish-allergy (Delhi).

The agent (LLM loop) is live-verified end-to-end:
`python -m tests.run_agent_e2e` (needs the backend running on :8830 +
the z-ai CLI; exercises the exact brief smoke test → confirm → place).

## Data

Until the official Twiggy dataset files arrive, `backend/data/` holds a
**deterministic synthetic dataset** (seed=42) matching the brief's shape
exactly: 120 restaurants (20 per city × 6 cities), 3,000 dishes, 40 eval
intents. It deliberately embeds traps: 14 closed restaurants, 7 restaurants
and 5 dishes carrying prompt-injection text in descriptions, 467
veg-sounding dishes with hidden peanut/egg allergen data, ~5% NULL
allergens/jain/egg fields (fail-closed tests), and >₹2,000 high-value items.

Regenerate / load / verify:

```bash
cd backend
python -m app.seed generate   # write restaurants.json, dishes.json, eval_intents.json
python -m app.seed load      # idempotent upsert into Postgres (run twice → no dupes)
python -m app.seed verify    # assert DB counts match the files
```

The loader is content-sniffing, not filename-based — dropping the official
files into `backend/data/` (any names) replaces the synthetic data with zero
loader changes.
