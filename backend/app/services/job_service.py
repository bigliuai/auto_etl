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

from ..core import clock, config
from ..db import connection, queries
from ..models.enums import (
    AutonomyMode,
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

# These are the only filesystem artefacts a completed job owns. Keeping this explicit
# avoids treating a corrupted `output_dir` database value as permission to empty a
# directory, and preserves any future, user-supplied notes in the run folder.
PURGE_ARTIFACTS = (
    "output.parquet", "sample.csv", "work.duckdb", "work.duckdb.wal", "run.log",
)


class JobError(Exception):
    """Refused before anything ran. A bad request unless a subclass says otherwise."""


class JobNotFound(JobError):
    """No such job. Separate from the base so the API layer does not have to read the
    message to tell a missing job from a malformed request — which is what it did, by
    testing whether the text ended in "does not exist"."""


class JobConflict(JobError):
    """The job exists and the request is coherent, but its state does not allow this:
    output already purged, a run that never finished, a damaged output path."""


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
        now = clock.iso_now()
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
            user=user,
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
        (job_id, seq, clock.iso_now(), kind.value, step.value if step else None,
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
        # Repairs are run-scoped. Applying them here, rather than updating `mappings`,
        # is the point of the recovery model: the next vendor file still starts from
        # the committed schema and has to earn its own repair.
        overrides = {
            row["target_id"]: row["value"]
            for row in conn.execute(
                "SELECT target_id, value FROM job_overrides WHERE job_id = ? AND target_type = 'mapping'",
                (job_id,),
            )
        }
        for column in columns:
            target_id = f"mappings.{column['master_field_id']}"
            if target_id in overrides:
                column["expression_sql"] = overrides[target_id]
        return {"job": job, "schema": schema, "columns": columns}


def _row(conn: sqlite3.Connection, job_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise JobNotFound(f"job {job_id} does not exist")
    return dict(row)

def recent(limit: int = 50) -> list[dict[str, Any]]:
    """Newest first, with the schema name the cards title themselves with. Events are
    left out: a list of twenty jobs is not twenty timelines, and the detail view fetches
    the one that is open."""
    with connection.transaction() as conn:
        return [
            dict(r) for r in conn.execute(
                "SELECT j.*, s.system_name AS schema_name FROM jobs j "
                "LEFT JOIN input_schemas s ON s.id = j.input_schema_id "
                "ORDER BY j.id DESC LIMIT ?",
                (limit,),
            )
        ]


def with_events(job_id: int) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with connection.transaction() as conn:
        row = _row(conn, job_id)
        name = conn.execute(
            "SELECT system_name FROM input_schemas WHERE id = ?", (row["input_schema_id"],)
        ).fetchone()
        row["schema_name"] = name["system_name"] if name else None
        row["mapping_fix"] = _mapping_fix_context(conn, row)
        events = [
            dict(r) for r in conn.execute(
                "SELECT * FROM job_events WHERE job_id = ? ORDER BY seq", (job_id,)
            )
        ]
        return row, events


def _mapping_fix_context(conn: sqlite3.Connection, job: dict[str, Any]) -> dict[str, Any] | None:
    """The current field's committed and effective mapping, for an interrupted run."""
    field_name = job.get("current_field")
    if job["status"] != JobStatus.INTERRUPTED.value or not field_name:
        return None
    row = conn.execute(
        "SELECT mf.id AS master_field_id, mf.name AS field_name, mf.dtype, mf.required, mf.regex, "
        "m.expression_sql AS committed_expression_sql "
        "FROM input_schemas s JOIN master_fields mf ON mf.master_schema_id = s.master_schema_id "
        "LEFT JOIN mappings m ON m.input_schema_id = s.id AND m.master_field_id = mf.id "
        "WHERE s.id = ? AND mf.name = ?",
        (job["input_schema_id"], field_name),
    ).fetchone()
    if row is None:
        return None
    context = dict(row)
    override = conn.execute(
        "SELECT value FROM job_overrides WHERE job_id = ? AND target_type = 'mapping' AND target_id = ?",
        (job["id"], f"mappings.{context['master_field_id']}"),
    ).fetchone()
    context["effective_expression_sql"] = (
        override["value"] if override else context["committed_expression_sql"]
    )
    return context


def for_file(inbox_file_id: int) -> list[dict[str, Any]]:
    """Every run of one file, newest first — the drop-to-run story told backwards."""
    with connection.transaction() as conn:
        return [
            dict(r) for r in conn.execute(
                "SELECT * FROM jobs WHERE inbox_file_id = ? ORDER BY id DESC",
                (inbox_file_id,),
            )
        ]


def resumable(job: dict[str, Any]) -> bool:
    """§3.11: only these states accept a resume. A finished job reruns as a child
    instead, so nothing already exported is ever written over."""
    return job["status"] in (
        JobStatus.INTERRUPTED.value, JobStatus.PAUSED.value, JobStatus.SCHEDULED.value,
    )


def purge_output(job_id: int, *, user: dict[str, Any]) -> None:
    """Remove this finished run's generated artefacts while retaining its history.

    The job id determines the only allowed directory; every file name is a constant.
    This is intentionally not an `rmtree`: an output record should never acquire the
    authority to erase arbitrary files merely because a path in SQLite was damaged.
    """
    job = get(job_id)
    if job["status"] != JobStatus.FINISHED.value:
        raise JobConflict("only a finished job has output to remove")
    if job.get("output_purged_at"):
        raise JobConflict("this job's generated files were already removed")

    expected_dir = (config.RUNS_DIR / str(job_id)).resolve()
    output_dir = Path(job["output_dir"]).resolve()
    if output_dir != expected_dir:
        raise JobConflict("the job output directory is invalid and cannot be removed")

    for name in PURGE_ARTIFACTS:
        artifact = output_dir / name
        try:
            if artifact.exists() or artifact.is_symlink():
                if artifact.is_dir():
                    raise JobConflict(f"refusing to remove unexpected directory {name}")
                artifact.unlink()
        except OSError as exc:
            raise JobConflict(f"could not remove {name}: {exc.strerror or str(exc)}") from exc

    purged_at = clock.iso_now()
    with connection.transaction() as conn:
        conn.execute("UPDATE jobs SET output_purged_at = ? WHERE id = ?", (purged_at, job_id))
        record_event(
            conn,
            job_id,
            kind=JobEventKind.INFO,
            message="Generated files removed — job history retained",
            payload={"artifacts": list(PURGE_ARTIFACTS), "output_purged_at": purged_at},
        )
        event_service.record(
            conn,
            user=user,
            verb=EventVerb.DELETED,
            object_type=EventObjectType.JOB,
            object_id=job_id,
            summary=f"{event_service.actor_name(user)} removed generated files for job {job_id}",
            detail={"artifacts": list(PURGE_ARTIFACTS)},
        )
