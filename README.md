# Twiggy Genie

AI food-ordering agent for the Twiggy dataset: FastAPI + PostgreSQL commerce
backend, MCP server (Streamable HTTP, 8 tools, per-user Bearer auth), and a
Next.js chat frontend with visible tool calls.

**Status: Day 1 — scaffold + database schema.** Full setup steps, demo logins,
feature status table, and eval results will be added as modules land.

## Layout

- `backend/` — FastAPI app (`app/`), official dataset (`data/`), tests (`tests/`)
- `frontend/` — Next.js App Router UI (Day 4)
- `evals/` — M6 evaluation harness (Day 5)

## Local dev

```bash
cp .env.example .env          # fill JWT_SECRET (and LLM key when agent lands)
docker compose up -d          # PostgreSQL 16 on :5432
cd backend && pip install -r requirements.txt
python -m pytest tests -v     # schema + seed tests (21 passing)
```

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
