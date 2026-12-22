"""App entrypoint — REST routers + MCP Streamable HTTP at /mcp.

Composition (FastMCP ASGI integration pattern): a single FastAPI app whose
lifespan chains the MCP session-manager lifespan, with the MCP http_app
mounted at "/" — its internal route is "/mcp", so MCP traffic lands on
/mcp exactly, while FastAPI's own routes (/api/..., /healthz) are matched
first (mounted sub-app only sees unmatched paths).
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth, chat, commerce, eval as eval_api  # noqa: A004


def create_app() -> FastAPI:
    """Build the composed app (REST + MCP at /mcp).

    Each call builds a fresh FastMCP http_app (its session manager runs only
    once per instance), so multiple processes/test clients never collide.
    """
    from app.mcp_server.server import build_mcp
    mcp_http = build_mcp().http_app(transport="streamable-http",
                                    stateless_http=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # chain the MCP session-manager's task-group lifecycle
        async with mcp_http.lifespan(mcp_http):
            yield

    api = FastAPI(title="Twiggy Genie", version="0.4.0", lifespan=lifespan)

    api.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "https://twiggy-genie-peach.vercel.app",
            "http://localhost:3000",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    api.include_router(auth.router)
    api.include_router(eval_api.router)
    api.include_router(commerce.router)
    api.include_router(chat.router)

    @api.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    # MCP Streamable HTTP: internal route "/mcp" surfaces at "/mcp"
    api.mount("/", mcp_http)
    return api


app = create_app()
