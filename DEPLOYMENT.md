# Deployment Guide

Two deployable units:

1. **Backend** — FastAPI (REST + MCP at `/mcp` + agent loop) on Render or
   Railway, with Postgres on Neon or Supabase.
2. **Frontend** — Next.js on Vercel, pointing at the backend origin.

The MCP server is part of the same FastAPI process (`/mcp`), so one web
service covers REST, MCP, and the agent.

## Backend service (Render / Railway)

**Build command**

```bash
pip install -r requirements.txt
```

**Start command**

```bash
cd backend && python -m app.seed load && python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT
```

- `--host 0.0.0.0 --port $PORT` is required (Render/Railway inject `$PORT`).
- `app.seed load` is idempotent (upsert by `dataset_id`); it seeds the
  official 120 restaurants / 3,000 dishes on first boot and is a no-op
  afterwards.
- The seed runs on every start; it takes a few seconds and is safe to re-run.

**Environment variables (backend)**

| Variable | Example | Notes |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://USER:PASSWORD@HOST/DB` | Must be the **psycopg** driver prefix (`postgresql+psycopg://…`), not `postgres://`. For Neon use the pooled connection string; for Supabase use the connection pooler URI (port 6543, `pgbouncer=true` compatible). |
| `JWT_SECRET` | output of `openssl rand -hex 32` | Required in prod; tokens are HS256-signed with it. |
| `JWT_ALGORITHM` | `HS256` | Optional (default). |
| `JWT_EXPIRES_MIN` | `1440` | Optional; 24 h default. |
| `MCP_BASE_URL` | `https://your-backend.onrender.com` | The agent loop calls this origin's `/mcp`. Set it to the backend's **public** URL in prod, otherwise the agent's MCP calls go to localhost. |
| `LLM_PROVIDER` | `groq` | `gemini` \| `groq` \| `openrouter` \| `openai`. Any OpenAI-compatible endpoint; default `openai`. |
| `LLM_API_KEY` | *(provider key)* | Required for the live agent chat (Gemini / Groq / OpenRouter / OpenAI key). Without it, `/api/chat` degrades gracefully to "LLM unavailable" — REST and `/mcp` still work fully. |
| `LLM_MODEL` | *(empty)* | Empty → provider default: `gemini-2.5-flash`, `llama-3.3-70b-versatile`, `meta-llama/llama-3.3-70b-instruct`, or `gpt-4o-mini`. |
| `LLM_BASE_URL` | *(empty)* | Empty → auto-derived from the provider; override for any custom OpenAI-compatible endpoint. |
| `ENVIRONMENT` | `prod` | Optional label. |

Note: `GET /healthz` exists for health checks; point the platform's health
monitor at it.

**Database provisioning (Neon / Supabase)**

- Create the project, copy the connection string.
- Replace the scheme with `postgresql+psycopg://`.
- Neon: use the pooled string (`-pooler` host) for serverless-style churn.
- Supabase: use the **Transaction pooler** URI (port 6543) if the backend
  runs with limited connections; the seed load needs a few connections only.
- No migrations to run — `app.seed load` creates missing tables
  (SQLModel `create_all`) and upserts the dataset; verified on a fresh
  empty database: load → verify OK (120 restaurants / 3,000 dishes / 9
  closed).

## Frontend service (Vercel)

**Root directory:** `frontend/` (or import the repo and set root to
`frontend`).

**Build command** (default): `npm run build` — no custom config needed.

**Environment variables (frontend)**

| Variable | Example | Notes |
| --- | --- | --- |
| `NEXT_PUBLIC_BACKEND_URL` | `https://your-backend.onrender.com` | Public origin of the FastAPI backend. No trailing slash. Client-side only (`NEXT_PUBLIC_*` is embedded at build time — set it in Vercel before building). |

## Local verification before deploy

```bash
python -m pytest tests -q                          # 80 tests (uses twiggy_test DB)
python -m uvicorn app.main:app --port 8000         # REST + /mcp + agent
# in another shell, with the server up:
python /home/z/my-project/scripts/live_mcp_check.py   # 17 live MCP checks
LLM_PROVIDER=... LLM_API_KEY=... python -m tests.run_agent_e2e   # live LLM flow
```

## Deploy-time checklist

- [ ] `JWT_SECRET` set to a fresh `openssl rand -hex 32` value
- [ ] `DATABASE_URL` uses `postgresql+psycopg://` scheme and the pooled host
- [ ] `MCP_BASE_URL` = backend public URL (agent → MCP loop target)
- [ ] `LLM_PROVIDER` + `LLM_API_KEY` set (live agent chat; graceful without)
- [ ] `NEXT_PUBLIC_BACKEND_URL` = backend public URL on Vercel
- [ ] After deploy: `POST /api/eval/token` → 201 with `access_token`, then
      `POST /mcp` tools/list with the Bearer token works from an incognito
      browser (or `curl`)
- [ ] Incognito check of the frontend URL: demo login + chat visible
