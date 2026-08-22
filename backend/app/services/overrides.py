"""Run-scoped human repairs.

The first repair surface is a mapping expression because MAP/VALIDATE failures identify
the output field precisely. The same table and addressing format will later carry agent,
delimiter, and precondition fixes without changing the engine's contract.
"""

from __future__ import annotations

from typing import Any

from ..core import clock
from ..db import connection
from ..etl import duckdb_util
from ..models.enums import JobEventKind, JobStatus, Source, Step
from . import job_service


class OverrideError(Exception):
    """A requested repair is not valid for this interrupted job."""


def apply_mapping_fix(
    job_id: int, field_name: str, expression_sql: str, *, user: dict[str, Any]
) -> None:
    """Validate and persist an expression for this job's failed mapping only.

    No `mappings` row is updated here. `job_service.run_context` overlays this value
    when the job resumes, keeping both the original schema and every other run intact.
    """
    expression = expression_sql.strip()
    if not expression:
        raise OverrideError("a replacement mapping expression is required")

    with connection.transaction() as conn:
        job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if job is None:
            raise OverrideError(f"job {job_id} does not exist")
        job = dict(job)
        if job["status"] != JobStatus.INTERRUPTED.value:
            raise OverrideError("only an interrupted job can be repaired")
        if not job["current_field"] or job["current_field"] != field_name:
            raise OverrideError("a repair may only change the field that interrupted this run")

        field = conn.execute(
            "SELECT mf.id, mf.name, m.expression_sql FROM master_fields mf "
            "LEFT JOIN mappings m ON m.master_field_id = mf.id AND m.input_schema_id = ? "
            "WHERE mf.master_schema_id = (SELECT master_schema_id FROM input_schemas WHERE id = ?) "
            "AND mf.name = ?",
            (job["input_schema_id"], job["input_schema_id"], field_name),
        ).fetchone()
        if field is None:
            raise OverrideError(f"{field_name} is not an output field for this job")
        field = dict(field)

        schema = dict(conn.execute(
            "SELECT * FROM input_schemas WHERE id = ?", (job["input_schema_id"],)
        ).fetchone())
        schema["fields"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM input_fields WHERE input_schema_id = ? ORDER BY ord",
                (job["input_schema_id"],),
            )
        ]
        # No sample: the replacement runs against this job's file, not the one the
        # schema was drafted from, so there is nothing here to preview it over.
        check = duckdb_util.check_expression(expression, schema)
        if not check.ok:
            raise OverrideError(check.error or "the replacement expression is invalid")

        target_id = f"mappings.{field['id']}"
        conn.execute(
            "INSERT INTO job_overrides (job_id, target_type, target_id, value, source, created_at) "
            "VALUES (?, 'mapping', ?, ?, ?, ?) "
            "ON CONFLICT(job_id, target_type, target_id) DO UPDATE SET "
            "value = excluded.value, source = excluded.source, created_at = excluded.created_at",
            (job_id, target_id, expression, Source.USER.value, clock.iso_now()),
        )
        job_service.record_event(
            conn,
            job_id,
            kind=JobEventKind.HUMAN_FIX,
            step=Step(job["current_step"]),
            field_name=field_name,
            message=f"Human fix saved — rewrote mapping for {field_name}",
            payload={
                "target_type": "mapping",
                "target_id": target_id,
                "old_value": field["expression_sql"],
                "new_value": expression,
            },
        )
