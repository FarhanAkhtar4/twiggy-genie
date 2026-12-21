const config = {
  // backend origin (FastAPI + MCP on one server)
  backend: process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000",
};

export function backendUrl(path) {
  return `${config.backend}${path}`;
}
