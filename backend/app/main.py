"""FastAPI app factory — mounts routers, WS hub, and starts the job scheduler.

Design: §1 (architecture), §4 (API surface).

Built incrementally: only the routers behind a shipped feature are mounted. Today
that's /api/auth, /api/inbox, /api/fs and /api/feed; the WS hub and the job scheduler
land with the ETL slice.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from .api import api_router, errors
from .core import config
from .db import connection, mongo_audit


@asynccontextmanager
async def lifespan(_: FastAPI):
    config.ensure_dirs()
    connection.init_db()
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="AutoETL", version="0.1.0", lifespan=lifespan)

    # What a refused request means, registered once for every service exception family
    # rather than restated in each route's try/except. See api/errors.py.
    errors.install(app)

    # No CORS middleware on purpose: vite.config.ts proxies /api and /ws to :8000,
    # so the SPA is same-origin in dev and the session cookie needs no exemption.
    app.include_router(api_router)

    @app.get("/api/health")
    def health() -> dict[str, object]:
        return {"status": "ok", "mongodb": mongo_audit.status()}

    return app


app = create_app()
