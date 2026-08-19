"""GET /feed — the Inbox activity feed (§2.1), which is `events` (§3.4) newest first.

The audit trail requirement and the feed are the same table, so this endpoint is also
the audit view; a filtered export is the same query with a WHERE.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from ...models.events import EventOut, FeedPage
from ...services import event_service
from .auth import current_user

router = APIRouter(prefix="/feed", tags=["feed"])


@router.get("", response_model=FeedPage)
def feed(
    limit: int = Query(default=50, ge=1, le=200),
    before_id: int | None = Query(default=None, description="keyset cursor from a previous page"),
    _user: dict[str, Any] = Depends(current_user),
) -> FeedPage:
    rows = event_service.recent(limit=limit, before_id=before_id)
    events = [EventOut.from_row(r) for r in rows]
    # A short page means the end; a full one means there is probably more.
    next_before_id = events[-1].id if len(events) == limit else None
    return FeedPage(events=events, next_before_id=next_before_id)
