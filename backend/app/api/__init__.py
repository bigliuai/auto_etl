"""Router registry — one place that knows every mounted router."""

from fastapi import APIRouter

from .routes import auth, feed, inbox

api_router = APIRouter(prefix="/api")
api_router.include_router(auth.router)
api_router.include_router(inbox.router)
api_router.include_router(inbox.fs_router)
api_router.include_router(feed.router)

__all__ = ["api_router"]
