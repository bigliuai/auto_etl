"""Pydantic models for jobs and their timeline (§3.11, §3.12).

`JobOut` carries the resolved policy the run was created under rather than a pointer to
current settings, matching the column it reads from: a finished job has to keep saying
what it was allowed to do, even after the dial moves.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field, field_validator

from .enums import AutonomyMode, autonomy_label


class JobCreate(BaseModel):
    """Either an inbox file or a bare path. A file is the drop-to-run story; a path is
    the manual re-run of something already on disk."""

    input_schema_id: int | None = None
    inbox_file_id: int | None = None
    input_path: str | None = None


class JobMappingFix(BaseModel):
    """A human replacement for the mapping that stopped this one run."""

    field_name: str = Field(min_length=1)
    expression_sql: str = Field(min_length=1)

    @field_validator("field_name", "expression_sql")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class JobSampleOut(BaseModel):
    """The browser-safe preview of a finished run's generated CSV sample."""

    headers: list[str]
    rows: list[list[str]]


class JobMappingContextOut(BaseModel):
    """The before/after logic a human needs to repair one interrupted run."""

    field_name: str
    committed_expression_sql: str | None = None
    effective_expression_sql: str | None = None
    dtype: str
    required: bool
    regex: str | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "JobMappingContextOut":
        return cls(
            field_name=row["field_name"],
            committed_expression_sql=row["committed_expression_sql"],
            effective_expression_sql=row["effective_expression_sql"],
            dtype=row["dtype"],
            required=bool(row["required"]),
            regex=row["regex"],
        )


class JobEventOut(BaseModel):
    """One timeline row. `message` is pre-rendered at write time (§3.12) — the frontend
    prints it verbatim, so the live view and the reload view cannot word things
    differently."""

    id: int
    seq: int
    ts: str
    kind: str
    step: str | None = None
    field_name: str | None = None
    message: str
    payload: dict[str, Any] | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "JobEventOut":
        raw = row.get("payload_json")
        return cls(
            id=row["id"],
            seq=row["seq"],
            ts=row["ts"],
            kind=row["kind"],
            step=row["step"],
            field_name=row["field_name"],
            message=row["message"],
            payload=json.loads(raw) if raw else None,
        )


class JobOut(BaseModel):
    id: int
    input_schema_id: int
    schema_name: str | None = None
    inbox_file_id: int | None = None
    parent_job_id: int | None = None
    input_path: str
    filename: str
    output_dir: str
    status: str
    current_step: str | None = None
    current_field: str | None = None
    autonomy_mode: str
    retry_budget: int
    #: The resolved policy as §2.4 names it — "Autopilot·2", not "auto" and a number
    #: the reader has to combine. Composed here so the job header, the dial and the
    #: audit summary cannot each word the same policy differently.
    autonomy_label: str
    rows_in: int | None = None
    rows_kept: int | None = None
    rows_out: int | None = None
    error_summary: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    output_purged_at: str | None = None
    created_at: str
    mapping_fix: JobMappingContextOut | None = None
    events: list[JobEventOut] = []

    @classmethod
    def from_row(cls, row: dict[str, Any], events: list[dict[str, Any]] | None = None) -> "JobOut":
        from pathlib import Path

        return cls(
            id=row["id"],
            input_schema_id=row["input_schema_id"],
            schema_name=row.get("schema_name"),
            inbox_file_id=row["inbox_file_id"],
            parent_job_id=row["parent_job_id"],
            input_path=row["input_path"],
            # Sent rather than derived in the client: the path is absolute and the card
            # shows a filename, and splitting a path is the server's convention to keep.
            filename=Path(row["input_path"]).name,
            output_dir=row["output_dir"],
            status=row["status"],
            current_step=row["current_step"],
            current_field=row["current_field"],
            autonomy_mode=row["autonomy_mode"],
            retry_budget=row["retry_budget"],
            autonomy_label=autonomy_label(
                AutonomyMode(row["autonomy_mode"]), row["retry_budget"]
            ),
            rows_in=row["rows_in"],
            rows_kept=row["rows_kept"],
            rows_out=row["rows_out"],
            error_summary=row["error_summary"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            output_purged_at=row.get("output_purged_at"),
            created_at=row["created_at"],
            mapping_fix=(JobMappingContextOut.from_row(row["mapping_fix"])
                         if row.get("mapping_fix") else None),
            events=[JobEventOut.from_row(e) for e in (events or [])],
        )
