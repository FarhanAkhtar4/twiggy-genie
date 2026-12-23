// backend origin (FastAPI + MCP on one server); trailing slashes and
// whitespace stripped so `${backend}/api/...` never doubles up regardless
// of how the env var is set on Vercel.
const raw = process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";

const config = {
  backend: String(raw).trim().replace(/\/+$/, ""),
};

export function backendUrl(path) {
  return `${config.backend}${path}`;
}
