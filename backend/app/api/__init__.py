"""Router registry — one place that knows every mounted router."""

from fastapi import APIRouter

from .routes import agent_tools, auth, feed, inbox, jobs, schemas, settings

api_router = APIRouter(prefix="/api")
api_router.include_router(auth.router)
api_router.include_router(inbox.router)
api_router.include_router(inbox.fs_router)
api_router.include_router(feed.router)
api_router.include_router(jobs.router)
api_router.include_router(schemas.router)
api_router.include_router(schemas.mappings_router)
api_router.include_router(agent_tools.router)
api_router.include_router(settings.router)

__all__ = ["api_router"]
