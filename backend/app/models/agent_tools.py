"""Request/response shapes for the agent tool surface (design §7) that don't already
have a model elsewhere. `check_expression` reuses `CheckRequest`/`CheckResponse` from
`models.schemas` — same call, same answer, tool or Studio keystroke."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ReadSampleOut(BaseModel):
    file_id: int
    lines: int
    text: str


class TestPatternIn(BaseModel):
    pattern: str


class TestPatternOut(BaseModel):
    valid: bool
    error: str | None = None
    matches: list[str] = []
    total: int = 0


class PreviewIn(BaseModel):
    input_schema_id: int
    master_field_id: int
    expression: str
    rows: int = 20


class PreviewOut(BaseModel):
    """§5.2's shape verbatim: `values[i]` is `{"in": {...}, "out": ..., "ok": bool}`,
    plain dicts rather than a nested model since the input columns are dynamic."""

    ok: bool
    error: str | None = None
    rows: int = 0
    pass_count: int = Field(default=0, serialization_alias="pass")
    fail: int = 0
    regex: str | None = None
    values: list[dict[str, Any]] = []

    model_config = {"populate_by_name": True}


class WriteProposalIn(BaseModel):
    task: str
    body: dict[str, Any]


class WriteProposalOut(BaseModel):
    path: str


# ------------------------------------------------------------------ repair's tools


class TryExpressionIn(BaseModel):
    job_id: int
    field: str
    expression: str


class TryExpressionOut(BaseModel):
    """design §6.2's shape: run against every row of this job's real `kept` table,
    not just the ones that failed — "must still hold for the old rows", mechanical."""

    parses: bool
    error: str | None = None
    rows_total: int = 0
    rows_pass: int = 0
    rows_fail: int = 0
    failures: list[str] = []


class PeekRowsIn(BaseModel):
    job_id: int
    columns: list[str] = Field(min_length=1)
    where: str = ""
    limit: int = 10


class PeekRowsOut(BaseModel):
    rows: list[dict[str, Any]] = []


class ResniffOut(BaseModel):
    """`fingerprint.sniff`'s own dict, plus the half-sentence `describe` composes —
    a deterministic re-measurement, not a guess (design §6.4)."""

    job_id: int
    ext: str | None = None
    delimiter: str | None = None
    ncols: int | None = None
    has_header: bool = False
    row_width: int | None = None
    encoding: str | None = None
    header_hash: str | None = None
    first_row_len: int | None = None
    description: str


class AttemptOut(BaseModel):
    attempt_no: int
    new_value: str | None = None
    outcome: str
    rationale: str | None = None
