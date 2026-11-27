"""FastAPI application factory."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from importlib.resources import files

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from promptsmith import __version__
from promptsmith.api.admin import router as admin_router
from promptsmith.api.openai_compat import router as openai_router
from promptsmith.bootstrap import Container, build_container
from promptsmith.config import Settings


def create_app(container: Container | None = None) -> FastAPI:
    settings = container.settings if container else Settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.container is None:
            app.state.container = build_container(settings)
            await app.state.container.start()  # injected containers are started by their owner
        try:
            yield
        finally:
            await app.state.container.aclose()

    app = FastAPI(title="PromptSmith", version=__version__, lifespan=lifespan)
    app.state.container = container  # injected containers skip lifespan construction (tests)
    app.include_router(openai_router)
    app.include_router(admin_router)

    # The dashboard: a static single-page app (built from ui/) that talks to the admin API.
    # Every /ui/... path returns the app so links like /ui/agents/billing/rollout work.
    dist = Path(str(files("promptsmith.ui").joinpath("dist")))
    if (dist / "index.html").is_file():
        app.mount("/ui/assets", StaticFiles(directory=dist / "assets"), name="ui-assets")
        index_html = (dist / "index.html").read_text()

        @app.get("/ui", response_class=HTMLResponse, include_in_schema=False)
        @app.get("/ui/{path:path}", response_class=HTMLResponse, include_in_schema=False)
        async def ui(path: str = "") -> str:
            return index_html
    else:
        @app.get("/ui", response_class=HTMLResponse, include_in_schema=False)
        async def ui_missing() -> str:
            return "<p>The dashboard isn't built. Run <code>npm ci && npm run build</code> in <code>ui/</code>, or use the Docker image.</p>"

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> dict:
        # Always 200: a pod without flag data still serves the fallback variant,
        # and failing readiness fleet-wide during a flag outage would drop calls.
        return {"status": "ok", "flags": "loaded" if app.state.container.evaluator.ready() else "fallback"}

    return app
