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
from typing import Any

from ..core import clock
from ..db import connection, mongo_audit
from ..models.enums import EventActor, EventObjectType, EventVerb


def actor_name(user: dict[str, Any] | None) -> str:
    """How a person is named in a summary sentence: their display name, or the local
    part of their email, or "system" when nobody was signed in.

    Lives here rather than in each service because it is a property of how an event
    reads, not of schemas or of intake — and it had been written out twice, with a
    third spelling inlined in `job_service`.
    """
    if not user:
        return "system"
    return user.get("display_name") or user["email"].split("@", 1)[0]


def _actor_of(user: dict[str, Any] | None) -> tuple[EventActor, int | None]:
    return (EventActor.USER, user["id"]) if user else (EventActor.SYSTEM, None)


def record(
    conn: sqlite3.Connection,
    *,
    verb: EventVerb,
    object_type: EventObjectType,
    summary: str,
    user: dict[str, Any] | None = None,
    actor: EventActor | None = None,
    object_id: int | None = None,
    actor_user_id: int | None = None,
    actor_detail: str | None = None,
    detail: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> int:
    """Append one row. Takes an open connection so the event commits in the same
    transaction as the thing it describes — an audit trail that can disagree with the
    data it audits is worse than none.

    Pass `user` for anything a person did and the actor columns follow from it; pass
    `actor` explicitly for the events nobody triggered — a match the scheduler made, a
    job that interrupted itself. Every caller used to derive the pair by hand, which is
    two lines of preamble per call site and two ways to get an audit row's author wrong.
    """
    if actor is None:
        actor, actor_user_id = _actor_of(user)
    cur = conn.execute(
        "INSERT INTO events (ts, actor, actor_user_id, actor_detail, verb, "
        "object_type, object_id, summary, detail_json, request_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            clock.iso_now(),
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
    event_id = int(cur.lastrowid)
    row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if row is not None:
        mongo_audit.mirror_event(dict(row))
    return event_id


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

    with connection.read() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
