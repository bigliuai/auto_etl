"""Router registry — one place that knows every mounted router."""

from fastapi import APIRouter

from .routes import auth

api_router = APIRouter(prefix="/api")
api_router.include_router(auth.router)

__all__ = ["api_router"]
