"""FastAPI entrypoint — minimal for Day 1; routers mount in later commits."""

from fastapi import FastAPI


def create_app() -> FastAPI:
    app = FastAPI(title="Twiggy Genie", version="0.1.0")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
