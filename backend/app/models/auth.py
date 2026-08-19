"""Pydantic models for register / login / me.

Email is validated by regex rather than pydantic's EmailStr: EmailStr needs the
separate `email-validator` package, which isn't in the pinned requirements. The
pattern below is deliberately permissive — it rejects obvious junk and guarantees
exactly one '@' so company_domain can split on it, and leaves the rest to reality.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

from ..core import config

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RegisterRequest(BaseModel):
    email: str
    password: str
    display_name: str = Field(min_length=1, max_length=120)

    @field_validator("display_name")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        # min_length only sees the raw value, so "   " gets this far.
        v = v.strip()
        if not v:
            raise ValueError("name is required")
        return v

    @field_validator("email")
    @classmethod
    def _valid_email(cls, v: str) -> str:
        v = v.strip()
        if not EMAIL_RE.match(v):
            raise ValueError("not a valid email address")
        return v

    @field_validator("password")
    @classmethod
    def _long_enough(cls, v: str) -> str:
        if len(v) < config.MIN_PASSWORD_LENGTH:
            raise ValueError(
                f"password must be at least {config.MIN_PASSWORD_LENGTH} characters"
            )
        return v


class LoginRequest(BaseModel):
    email: str
    password: str


class UserOut(BaseModel):
    """The user chip in the header strip (§2.1), and whatever else needs identity."""

    id: int
    email: str
    display_name: str
    company_domain: str
    created_at: str
    last_login_at: str | None = None
