"""Register, authenticate, and the session lifecycle.

Sessions are server-side rows, not JWTs: §3.14 already models `session` as an object
type with `login`/`logout` verbs, which means sessions are things that get created
and destroyed and referenced by the audit trail. A stateless token can't be revoked,
and the WebSocket handshake gets authentication for free from a cookie.
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from typing import Any

from ..core import clock, config, security
from ..db import connection


class AuthError(Exception):
    """Base for anything the routes turn into a 4xx."""


class EmailTaken(AuthError):
    pass


class BadCredentials(AuthError):
    pass


def _company_domain(email: str) -> str:
    return email.split("@", 1)[1].lower()


# ---------------------------------------------------------------- users


def register(email: str, password: str, display_name: str) -> dict[str, Any]:
    email = email.strip()
    row_values = (
        email,
        display_name.strip(),
        _company_domain(email),
        security.hash_password(password),
        clock.iso_now(),
    )
    try:
        with connection.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO users (email, display_name, company_domain, password_hash, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                row_values,
            )
            user_id = cur.lastrowid
            return dict(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())
    except sqlite3.IntegrityError as exc:
        # The UNIQUE index on users.email is COLLATE NOCASE, so this also catches
        # someone re-registering with different capitalisation.
        raise EmailTaken(f"{email} is already registered") from exc


def authenticate(email: str, password: str) -> dict[str, Any]:
    with connection.read() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (email.strip(),)
        ).fetchone()

        if row is None:
            # Spend the same ~50 ms a real verify costs, so response time doesn't
            # reveal whether the account exists.
            security.waste_time_like_a_verify()
            raise BadCredentials("email or password is incorrect")

        if not security.verify_password(password, row["password_hash"]):
            raise BadCredentials("email or password is incorrect")

        now = clock.iso_now()
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, row["id"]))
        user = dict(row)
        user["last_login_at"] = now
        return user


def get_user(user_id: int) -> dict[str, Any] | None:
    with connection.read() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------- sessions


def create_session(user_id: int) -> tuple[str, datetime]:
    """Mint a session. Returns the raw token for the cookie — the DB only sees its hash."""
    token, token_hash = security.new_session_token()
    now = clock.now()
    expires = now + timedelta(hours=config.SESSION_TTL_HOURS)

    with connection.transaction() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (token_hash, user_id, clock.iso(now), clock.iso(expires)),
        )
    return token, expires


def resolve_session(token: str | None) -> dict[str, Any] | None:
    """Return the user for a live session, or None. Expired and revoked both read as None."""
    if not token:
        return None

    with connection.read() as conn:
        row = conn.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token_hash = ? AND s.revoked_at IS NULL AND s.expires_at > ?",
            (security.hash_token(token), clock.iso_now()),
        ).fetchone()
        return dict(row) if row else None


def revoke_session(token: str | None) -> None:
    """Idempotent — logging out twice, or with a stale cookie, is not an error."""
    if not token:
        return
    with connection.transaction() as conn:
        conn.execute(
            "UPDATE sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
            (clock.iso_now(), security.hash_token(token)),
        )
