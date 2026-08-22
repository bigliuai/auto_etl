"""The agent tool surface (design §7): read_sample, list_masters, get_master,
test_filename_pattern, check_expression, preview_expression, write_proposal, plus
repair's four — try_expression, peek_rows, resniff_file, get_attempts.

Unauthenticated by design — the caller is a sandboxed sub-agent or an MCP server
proxying to it, not a browser session, and §2.1's read/write scopes (`data/samples`
in, `data/proposals` out, and for repair — §6.3 — this job's real `work.duckdb`) are
the boundary that matters here, not a login. Every route still round-trips through
FastAPI, so every agent action that writes anything lands in `events` regardless of
which of the three bridge modes called it.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import ValidationError

from ...models.agent_tools import (
    AttemptOut,
    PeekRowsIn,
    PeekRowsOut,
    PreviewIn,
    PreviewOut,
    ReadSampleOut,
    ResniffOut,
    TestPatternIn,
    TestPatternOut,
    TryExpressionIn,
    TryExpressionOut,
    WriteProposalIn,
    WriteProposalOut,
)
from ...models.schemas import CheckRequest, CheckResponse
from ...services import agent_tools_service, schema_service
from ...services.schema_service import Invalid

router = APIRouter(prefix="/agent-tools", tags=["agent-tools"])


@router.get("/read_sample", response_model=ReadSampleOut)
def read_sample(file_id: int, lines: int = Query(default=50, ge=1, le=200)) -> ReadSampleOut:
    text = agent_tools_service.read_sample(file_id, lines)
    return ReadSampleOut(file_id=file_id, lines=lines, text=text)


@router.get("/list_masters")
def list_masters() -> list[dict[str, Any]]:
    """The index (§4.2). Committed only: a draft master is not a selectable target."""
    masters = schema_service.list_masters(status="committed")
    return [
        {"id": m["id"], "name": m["name"], "description": m["description"]}
        for m in masters
    ]


@router.get("/get_master/{master_id}")
def get_master(master_id: int) -> dict[str, Any]:
    """Full field list for one candidate master, not every master (§4.2)."""
    master = schema_service.get_master(master_id)
    return {
        "id": master["id"],
        "name": master["name"],
        "description": master["description"],
        "fields": [
            {
                "name": f["name"],
                "description": f["description"],
                "dtype": f["dtype"],
                "regex": f["regex"],
                "required": bool(f["required"]),
                "example_value": f["example_value"],
            }
            for f in master["fields"]
        ],
    }


@router.post("/test_filename_pattern", response_model=TestPatternOut)
def test_filename_pattern(body: TestPatternIn) -> TestPatternOut:
    return TestPatternOut(**agent_tools_service.test_filename_pattern(body.pattern))


@router.post("/check_expression", response_model=CheckResponse)
def check_expression(body: CheckRequest) -> CheckResponse:
    """Same call `POST /mappings/check` makes — the Studio's `↻` and the `map` agent's
    per-field loop are the same code path with a different caller (design §5.3)."""
    result = schema_service.check(body.input_schema_id, body.expression, body.kind)
    return CheckResponse(ok=result.ok, error=result.error, preview=result.preview)


@router.post("/preview_expression", response_model=PreviewOut)
def preview_expression(body: PreviewIn) -> PreviewOut:
    result = schema_service.preview(
        body.input_schema_id, body.expression, body.master_field_id, body.rows
    )
    return PreviewOut(
        ok=result["ok"],
        error=result.get("error"),
        rows=result.get("rows", 0),
        pass_count=result.get("pass", 0),
        fail=result.get("fail", 0),
        regex=result.get("regex"),
        values=result.get("values", []),
    )


@router.post("/write_proposal", response_model=WriteProposalOut)
def write_proposal(body: WriteProposalIn) -> WriteProposalOut:
    """The only write channel (§4.2, §7). A validation failure comes back as a plain
    422 with Pydantic's own error detail, so a model driving this tool sees exactly
    what to fix and can retry in the same turn rather than the caller crashing."""
    try:
        path = agent_tools_service.write_proposal(body.task, body.body)
    except ValidationError as exc:
        raise Invalid(f"proposal failed validation: {exc}") from exc
    return WriteProposalOut(path=str(path))


# ------------------------------------------------------------------- repair's tools


@router.post("/try_expression", response_model=TryExpressionOut)
def try_expression(body: TryExpressionIn) -> TryExpressionOut:
    """§6.2's centerpiece — the candidate runs against every row of this job's real
    `kept` table, not just the ones VALIDATE flagged, so a repair proposal arrives
    already tested rather than merely reasoned about."""
    return TryExpressionOut(**agent_tools_service.try_expression(body.job_id, body.field, body.expression))


@router.post("/peek_rows", response_model=PeekRowsOut)
def peek_rows(body: PeekRowsIn) -> PeekRowsOut:
    """The raw source behind a set of failing rows (§6.3) — a bounded exception to
    "samples only", capped server-side regardless of what `limit` asks for."""
    rows = agent_tools_service.peek_rows(body.job_id, body.columns, body.where, body.limit)
    return PeekRowsOut(rows=rows)


@router.get("/resniff_file/{job_id}", response_model=ResniffOut)
def resniff_file(job_id: int) -> ResniffOut:
    """A deterministic re-measurement of this job's real file (§6.4) — removes the
    guess for a delimiter, encoding or column-count fix."""
    return ResniffOut(**agent_tools_service.resniff_file(job_id))


@router.get("/get_attempts", response_model=list[AttemptOut])
def get_attempts(job_id: int, issue_key: str) -> list[AttemptOut]:
    """What has already been tried on this issue (§6.1), oldest first."""
    return [AttemptOut(**row) for row in agent_tools_service.get_attempts(job_id, issue_key)]
