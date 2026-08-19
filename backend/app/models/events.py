"""Pydantic models for events, feed cards, and audit export (§2.1, §3.4)."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel


class EventOut(BaseModel):
    """One activity-feed card. `summary` is pre-rendered at insert (§3.4) — the
    frontend never formats, so the feed and the audit export read identically."""

    id: int
    ts: str
    actor: str
    actor_user_id: int | None = None
    actor_detail: str | None = None
    verb: str
    object_type: str
    object_id: int | None = None
    summary: str
    detail: dict[str, Any] | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "EventOut":
        raw = row.get("detail_json")
        return cls(
            id=row["id"],
            ts=row["ts"],
            actor=row["actor"],
            actor_user_id=row.get("actor_user_id"),
            actor_detail=row.get("actor_detail"),
            verb=row["verb"],
            object_type=row["object_type"],
            object_id=row.get("object_id"),
            summary=row["summary"],
            detail=json.loads(raw) if raw else None,
        )


class FeedPage(BaseModel):
    """Keyset-paginated: `next_before_id` is the cursor, null when the feed is exhausted."""

    events: list[EventOut]
    next_before_id: int | None = None
