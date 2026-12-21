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
python -m pytest tests -v     # schema integrity tests
```
