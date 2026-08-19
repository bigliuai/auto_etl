"""Password hashing and session tokens.

scrypt from the stdlib rather than bcrypt/argon2: requirements.txt is pinned so the
GB10 resolves the same versions, and nothing there compiles from source. One less
wheel to be wrong about on hackathon morning.

Stored format is self-describing —

    scrypt$16384$8$1$<salt_b64>$<key_b64>

— so the work factors travel with each hash. Raising SCRYPT_N later keeps old
passwords verifiable; they upgrade on next login rather than locking anyone out.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from . import config

_DUMMY_HASH: str | None = None


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=config.SCRYPT_N,
        r=config.SCRYPT_R,
        p=config.SCRYPT_P,
        dklen=32,
    )
    return f"scrypt${config.SCRYPT_N}${config.SCRYPT_R}${config.SCRYPT_P}${_b64(salt)}${_b64(key)}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verify against a stored hash. False on any malformed value."""
    try:
        scheme, n, r, p, salt_b64, key_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = _unb64(key_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def waste_time_like_a_verify() -> None:
    """Burn one scrypt round when the email doesn't exist.

    Without this, "no such user" returns in microseconds and "wrong password" takes
    ~50 ms, which turns the login endpoint into an account-enumeration oracle for
    anyone with a stopwatch.
    """
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_hex(16))
    verify_password("wrong", _DUMMY_HASH)


def new_session_token() -> tuple[str, str]:
    """Return (token_for_the_cookie, sha256_hex_for_the_db).

    The database never sees the token itself, so a leaked dump can't be replayed as
    a live session.
    """
    token = secrets.token_urlsafe(32)
    return token, hash_token(token)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
