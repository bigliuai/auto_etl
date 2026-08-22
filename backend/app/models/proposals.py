"""Proposal schemas (design §8) — what crosses the bridge from an agent task back to
the orchestrator. Strict, and validated here rather than trusted: a proposal that
fails this model is a failed attempt for the caller to revise, never free-form JSON
the rest of the system has to defend itself against.

One model per task. `write_proposal` looks the task up in `PROPOSAL_SCHEMAS` and
validates the body against it before anything touches disk.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .enums import Confidence, TargetType


class AlignmentRow(BaseModel):
    """One master field's source columns (§4.3) — the artifact `map` narrows against,
    and the thing §9's `source_fields_json` check compares a written expression to."""

    master_field: str
    source_fields: list[str] = Field(default_factory=list)
    confidence: Confidence
    note: str = ""


class IdentifyProposal(BaseModel):
    task: Literal["identify"] = "identify"
    file_id: int
    vendor: str
    master_schema_id: int
    confidence: Confidence
    filename_patterns: list[str] = Field(min_length=1)
    field_names: list[str] | None = None   # non-null only for headerless files
    alignment: list[AlignmentRow]
    rationale: str


class MapProposal(BaseModel):
    task: Literal["map"] = "map"
    input_schema_id: int
    master_field_id: int
    expression_sql: str
    source_fields: list[str] = Field(default_factory=list)
    confidence: Confidence
    rationale: str


class VerifiedResult(BaseModel):
    """`try_expression`'s result, carried so the diff card can show what was actually
    tested rather than take the rationale's word for it."""

    rows_total: int
    rows_pass: int
    rows_fail: int


class RepairProposal(BaseModel):
    task: Literal["repair"] = "repair"
    job_id: int
    issue_key: str
    target_type: TargetType
    target_id: str
    new_value: str
    verified: VerifiedResult | None = None
    rationale: str


PROPOSAL_SCHEMAS: dict[str, type[BaseModel]] = {
    "identify": IdentifyProposal,
    "map": MapProposal,
    "repair": RepairProposal,
}
