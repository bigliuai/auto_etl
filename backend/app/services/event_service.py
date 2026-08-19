"""Event writing: the events audit rows and the job_events timeline rows, each
pre-rendering its own one-line summary and broadcasting over the WS hub.

Today only the `events` half exists — job_events lands with the ETL slice, and the WS
hub with the live feed. The summary is composed here, at insert, because §3.4 pins it:
the feed renders straight from this column without joining five tables or parsing JSON,
which is also what makes the audit export a plain `SELECT * ORDER BY ts`.

§4 specifies audit as middleware. It is called explicitly from the services for now —
middleware needs a request-scoped actor and a request_id, and both arrive with the
audit slice. The column is already here so those rows correlate retroactively.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from ..db import connection
from ..models.enums import EventActor, EventObjectType, EventVerb


def _iso_now() -> str:
    """ISO-8601 UTC with a Z suffix — §3.0's timestamp convention."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record(
    conn: sqlite3.Connection,
    *,
    actor: EventActor,
    verb: EventVerb,
    object_type: EventObjectType,
    summary: str,
    object_id: int | None = None,
    actor_user_id: int | None = None,
    actor_detail: str | None = None,
    detail: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> int:
    """Append one row. Takes an open connection so the event commits in the same
    transaction as the thing it describes — an audit trail that can disagree with the
    data it audits is worse than none."""
    cur = conn.execute(
        "INSERT INTO events (ts, actor, actor_user_id, actor_detail, verb, "
        "object_type, object_id, summary, detail_json, request_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            _iso_now(),
            actor.value,
            actor_user_id,
            actor_detail,
            verb.value,
            object_type.value,
            object_id,
            summary,
            json.dumps(detail) if detail is not None else None,
            request_id,
        ),
    )
    return int(cur.lastrowid)


def recent(limit: int = 50, before_id: int | None = None) -> list[dict[str, Any]]:
    """The activity feed, newest first (§2.1). Keyset paginated on id rather than
    OFFSET: new rows arrive while someone is scrolling, and OFFSET would show them a
    row twice."""
    sql = "SELECT * FROM events"
    params: list[Any] = []
    if before_id is not None:
        sql += " WHERE id < ?"
        params.append(before_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    conn = connection.connect()
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()
