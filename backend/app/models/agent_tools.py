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
    task: str
    key: str
