"""/auth — register, login, logout, me.

§6 lists real auth as a deliberate cut ("fake user chip"). This puts it back, because
every `created_by` column and `events.actor_user_id` wants a real user id behind it.

The session token rides in an httpOnly cookie: JavaScript can't read it, so an XSS
bug can't exfiltrate it, and the WebSocket handshake carries it without extra work.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status

from ...core import config
from ...models.auth import LoginRequest, RegisterRequest, UserOut
from ...services import auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


def _to_out(user: dict[str, Any]) -> UserOut:
    """Explicit field pick — password_hash can never fall into a response by accident."""
    return UserOut(
        id=user["id"],
        email=user["email"],
        display_name=user["display_name"],
        company_domain=user["company_domain"],
        created_at=user["created_at"],
        last_login_at=user["last_login_at"],
    )


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=config.SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        secure=config.COOKIE_SECURE,
        max_age=config.SESSION_TTL_HOURS * 3600,
        path="/",
    )


def current_user(
    session: str | None = Cookie(default=None, alias=config.SESSION_COOKIE),
) -> dict[str, Any]:
    """Dependency for anything that needs an identity. 401 when there isn't one."""
    user = auth_service.resolve_session(session)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="not authenticated"
        )
    return user


def optional_user(
    session: str | None = Cookie(default=None, alias=config.SESSION_COOKIE),
) -> dict[str, Any] | None:
    """Same, but for endpoints that render differently when signed out."""
    return auth_service.resolve_session(session)


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, response: Response) -> UserOut:
    """Create an account and sign in with it — no separate login round-trip."""
    try:
        user = auth_service.register(body.email, body.password, body.display_name)
    except auth_service.EmailTaken as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    token, _ = auth_service.create_session(user["id"])
    _set_session_cookie(response, token)
    return _to_out(user)


@router.post("/login", response_model=UserOut)
def login(body: LoginRequest, response: Response) -> UserOut:
    try:
        user = auth_service.authenticate(body.email, body.password)
    except auth_service.BadCredentials as exc:
        # Deliberately the same message for unknown-email and wrong-password.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)
        ) from exc

    token, _ = auth_service.create_session(user["id"])
    _set_session_cookie(response, token)
    return _to_out(user)


# response_class + no return annotation: FastAPI asserts that a 204 route declares
# no body, and a `-> None` annotation still counts as declaring one.
@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def logout(
    response: Response,
    session: str | None = Cookie(default=None, alias=config.SESSION_COOKIE),
):
    """Idempotent: no cookie, expired cookie, or already logged out all succeed."""
    auth_service.revoke_session(session)
    response.delete_cookie(key=config.SESSION_COOKIE, path="/")


@router.get("/me", response_model=UserOut)
def me(user: dict[str, Any] = Depends(current_user)) -> UserOut:
    return _to_out(user)
