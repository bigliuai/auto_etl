"""Job service — the status state machine, scheduler, and rerun lineage (§3.11).
Reruns always create a child job with a fresh output_dir; nothing is overwritten.

Every write here is its own short transaction rather than one long one wrapping the
run. A job takes seconds and the timeline is supposed to fill in *while* it does, so
holding a SQLite write lock for the duration would trade the live view for nothing.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ..core import config
from ..db import connection, queries
from ..models.enums import (
    AutonomyMode,
    EventActor,
    EventObjectType,
    EventVerb,
    JobEventKind,
    JobStatus,
    SchemaStatus,
    Step,
)
from . import event_service

#: Until §3.3's `default_settings` row exists, this is the global half of the autonomy
#: resolution. `review` rather than `auto` because the conservative default is the one
#: that cannot surprise anyone, and the dial is a demo beat, not a hidden behaviour.
DEFAULT_AUTONOMY = AutonomyMode.REVIEW
DEFAULT_RETRY_BUDGET = 1


class JobError(Exception):
    """Refused before anything ran."""


def _iso_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_autonomy(schema: dict[str, Any]) -> tuple[AutonomyMode, int]:
    """job > schema > global, resolved once at creation and then copied onto the row.

    `auto:2` packs mode and budget into one token (§3.8), so it is parsed here rather
    than stored parsed — the override is a single human-editable string in the Studio.
    """
    override = (schema.get("autonomy_override") or "").strip()
    if not override:
        return DEFAULT_AUTONOMY, DEFAULT_RETRY_BUDGET
    if override.startswith("auto"):
        _, _, budget = override.partition(":")
        return AutonomyMode.AUTO, int(budget) if budget.isdigit() else DEFAULT_RETRY_BUDGET
    if override in (AutonomyMode.MANUAL.value, AutonomyMode.REVIEW.value):
        # Neither mode lets the agent act unattended, so neither gets a retry budget:
        # the first issue interrupts and waits for a human.
        return AutonomyMode(override), 0
    return DEFAULT_AUTONOMY, DEFAULT_RETRY_BUDGET


def create(
    input_schema_id: int,
    *,
    input_path: str | None = None,
    inbox_file_id: int | None = None,
    parent_job_id: int | None = None,
    user: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Queue one run. The schema must be committed — a draft is by definition still
    being argued about, and §3.11 makes that a creation-time check rather than something
    the engine discovers halfway through.
    """
    with connection.transaction() as conn:
        schema = conn.execute(
            "SELECT * FROM input_schemas WHERE id = ?", (input_schema_id,)
        ).fetchone()
        if schema is None:
            raise JobError(f"input schema {input_schema_id} does not exist")
        schema = dict(schema)
        if schema["status"] != SchemaStatus.COMMITTED.value:
            raise JobError(
                f"input schema {input_schema_id} is {schema['status']}; only a committed "
                "schema can run a job"
            )

        path = input_path
        if path is None and inbox_file_id is not None:
            row = conn.execute(
                "SELECT path FROM inbox_files WHERE id = ?", (inbox_file_id,)
            ).fetchone()
            if row is None:
                raise JobError(f"inbox file {inbox_file_id} does not exist")
            path = row["path"]
        if not path:
            raise JobError("a job needs either an input_path or an inbox_file_id")

        mode, budget = _resolve_autonomy(schema)
        now = _iso_now()
        cur = conn.execute(
            "INSERT INTO jobs (input_schema_id, inbox_file_id, parent_job_id, input_path, "
            "output_dir, status, autonomy_mode, retry_budget, created_by, created_at) "
            "VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?)",
            (input_schema_id, inbox_file_id, parent_job_id, path,
             JobStatus.QUEUED.value, mode.value, budget,
             user["id"] if user else None, now),
        )
        job_id = cur.lastrowid
        # The directory is `<runs_root>/<job_id>`, which cannot be known before the
        # insert assigns the id — hence the empty string above and this update.
        output_dir = config.RUNS_DIR / str(job_id)
        conn.execute("UPDATE jobs SET output_dir = ? WHERE id = ?", (str(output_dir), job_id))

        event_service.record(
            conn,
            actor=EventActor.USER if user else EventActor.SYSTEM,
            actor_user_id=user["id"] if user else None,
            verb=EventVerb.RAN,
            object_type=EventObjectType.JOB,
            object_id=job_id,
            summary=f"Queued {Path(path).name} for {schema['system_name']}",
            detail={"input_schema_id": input_schema_id, "autonomy_mode": mode.value},
        )
        return _row(conn, job_id)


def record_event(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    kind: JobEventKind,
    message: str,
    step: Step | None = None,
    field_name: str | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    """Append one timeline row, allocating `seq` from what is already there.

    Allocated inside the caller's transaction rather than by an autoincrement, because
    §3.12's ordering has to be per-job and gapless — a global counter would leave a
    job's timeline numbered 41, 47, 52 as soon as two runs overlap.
    """
    seq = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 FROM job_events WHERE job_id = ?", (job_id,)
    ).fetchone()[0]
    cur = conn.execute(
        "INSERT INTO job_events (job_id, seq, ts, kind, step, field_name, message, "
        "payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (job_id, seq, _iso_now(), kind.value, step.value if step else None,
         field_name, message, json.dumps(payload) if payload else None),
    )
    return cur.lastrowid


def update(job_id: int, **columns: Any) -> None:
    """Patch the job row. Small and untyped on purpose — the engine sets three or four
    columns at a time as it moves, and a named method per transition would be ceremony
    around one UPDATE."""
    if not columns:
        return
    sets = ", ".join(f"{name} = ?" for name in columns)
    with connection.transaction() as conn:
        conn.execute(f"UPDATE jobs SET {sets} WHERE id = ?", (*columns.values(), job_id))


def get(job_id: int) -> dict[str, Any]:
    with connection.transaction() as conn:
        return _row(conn, job_id)


def events(job_id: int) -> list[dict[str, Any]]:
    with connection.transaction() as conn:
        return [
            dict(r) for r in conn.execute(
                "SELECT * FROM job_events WHERE job_id = ? ORDER BY seq", (job_id,)
            )
        ]


def run_context(job_id: int) -> dict[str, Any]:
    """Everything the engine needs, read once: the job, its schema with parse settings
    and source fields, and the output columns with their expressions and rules."""
    with connection.transaction() as conn:
        job = _row(conn, job_id)
        schema = dict(conn.execute(
            "SELECT * FROM input_schemas WHERE id = ?", (job["input_schema_id"],)
        ).fetchone())
        schema["fields"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM input_fields WHERE input_schema_id = ? ORDER BY ord",
                (schema["id"],),
            )
        ]
        columns = [
            dict(r) for r in conn.execute(
                queries.ENGINE_COLUMNS,
                {"input_schema_id": schema["id"],
                 "master_schema_id": schema["master_schema_id"]},
            )
        ]
        return {"job": job, "schema": schema, "columns": columns}


def _row(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise JobError(f"job {job_id} does not exist")
    return dict(row)
