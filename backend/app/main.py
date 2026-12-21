"""FastAPI entrypoint — routers: healthz, auth, eval, commerce (MCP mounts Day 3)."""

from fastapi import FastAPI

from app.api import auth, commerce, eval as eval_api  # noqa: A004


def create_app() -> FastAPI:
    app = FastAPI(title="Twiggy Genie", version="0.2.0")
    app.include_router(auth.router)
    app.include_router(eval_api.router)
    app.include_router(commerce.router)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
