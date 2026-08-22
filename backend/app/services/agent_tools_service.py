"""Backing logic for the agent tool surface that isn't already owned by another
service (design §7): `read_sample`, `test_filename_pattern`, and `write_proposal`,
the only write channel. `list_masters`, `get_master`, `check_expression` and
`preview_expression` need no wrapper here — the routes call `schema_service`
directly, unchanged, tool or not.

`try_expression`, `peek_rows`, `resniff_file` and `get_attempts` are `repair`'s four
tools (design §6.1-6.4). Unlike everything above, they read a job's *real* data — a
deliberate, bounded exception to "samples only" (§6.3) — because a repair that has
never seen the rows it must not break is not a repair, only a guess.

Reuses `schema_service`'s `NotFound`/`Invalid` rather than a second exception
family: the route-level translation in `api/errors.py` already knows what those two
mean, and a third meaning for "not found" is not worth inventing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..core import config
from ..db import connection
from ..etl import precondition
from ..etl.duckdb_util import _ident, _literal
from ..etl.engine import WORK_DB
from ..etl.errors import first_line
from ..models.enums import EventActor, EventObjectType, EventVerb
from ..models.proposals import PROPOSAL_SCHEMAS
from . import event_service, fingerprint, job_service
from .schema_service import Invalid, NotFound

#: `validator.SAMPLE_FAILURES`'s twin — enough to see the shape of a problem, and few
#: enough that a wholly broken expression does not write a novel into a tool result.
SAMPLE_FAILURES = 5

#: `peek_rows`'s hard ceiling (design §6.3) — a bounded exception to "samples only",
#: not an open one. Enforced here regardless of what the caller asks for.
PEEK_ROWS_MAX = 10


def read_sample(file_id: int, lines: int = 50) -> str:
    """The one thing context cannot pre-chew (design §4.2): the file's own head,
    verbatim. Reads `data/samples/` only — the source file may live anywhere."""
    with connection.read() as conn:
        row = conn.execute(
            "SELECT sample_path FROM inbox_files WHERE id = ?", (file_id,)
        ).fetchone()
    if row is None or not row["sample_path"]:
        raise NotFound(f"file {file_id} has no sample")
    path = Path(row["sample_path"])
    if not path.exists():
        raise NotFound(f"sample for file {file_id} is missing on disk")

    text = path.read_text(encoding="utf-8", errors="replace")
    return "\n".join(text.splitlines()[: max(1, lines)])


def test_filename_pattern(pattern: str) -> dict[str, Any]:
    """Run a proposed regex against every filename ever added (design §4.2) — the
    only `identify` output with blast radius beyond its own draft, so it gets the
    same tester the Studio gives a human before a pattern is committed."""
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        return {"valid": False, "error": str(exc), "matches": [], "total": 0}

    with connection.read() as conn:
        names = [
            r[0] for r in conn.execute("SELECT original_filename FROM inbox_files")
        ]
    matches = [name for name in names if compiled.fullmatch(name)]
    return {"valid": True, "error": None, "matches": matches, "total": len(names)}


def _proposal_dir(task: str) -> Path:
    d = config.PROPOSALS_DIR / task
    d.mkdir(parents=True, exist_ok=True)
    return d


def _proposal_key(task: str, proposal: Any) -> str:
    """The filename one proposal lands under — stable per target, so a later revision
    for the same target overwrites the draft rather than accumulating beside it."""
    if task == "identify":
        return f"file-{proposal.file_id}"
    if task == "map":
        return f"schema-{proposal.input_schema_id}-field-{proposal.master_field_id}"
    return proposal.issue_key.replace(":", "_")  # repair


_OBJECT_TYPE = {
    "identify": EventObjectType.FILE,
    "map": EventObjectType.MAPPING,
    "repair": EventObjectType.JOB,
}


def _object_id(task: str, proposal: Any) -> int:
    if task == "identify":
        return proposal.file_id
    if task == "map":
        return proposal.master_field_id
    return proposal.job_id  # repair


def write_proposal(task: str, body: dict[str, Any]) -> Path:
    """The only write channel (design §4.2, §6, §7). Validates `body` against the
    task's strict proposal schema and drops it into `data/proposals/<task>/`. A
    proposal that fails validation raises `pydantic.ValidationError` — a failed
    attempt for the caller to revise, never a stored file.

    Also the structured-output mechanism for `bridge` mode: OpenClaw's Gateway
    ignores `response_format`, so this is the single tool call a model is forced
    into, and its validation error is what lets a model correct itself in-loop.
    """
    schema_cls = PROPOSAL_SCHEMAS.get(task)
    if schema_cls is None:
        raise Invalid(f"unknown task {task!r}")

    proposal = schema_cls.model_validate(body)  # raises pydantic.ValidationError
    path = _proposal_dir(task) / f"{_proposal_key(task, proposal)}.json"
    path.write_text(proposal.model_dump_json(indent=2), encoding="utf-8")

    with connection.transaction() as conn:
        event_service.record(
            conn,
            actor=EventActor.AGENT,
            verb=EventVerb.PROPOSED,
            object_type=_OBJECT_TYPE[task],
            object_id=_object_id(task, proposal),
            summary=f"agent proposed a {task} fix" if task == "repair"
            else f"agent proposed {task}: {proposal.rationale.splitlines()[0][:120]}",
            detail={"task": task, "path": str(path)},
        )
    return path


# --------------------------------------------------------------------- repair's tools


def _work_db(job: dict[str, Any]) -> Path:
    path = Path(job["output_dir"]) / WORK_DB
    if not path.exists():
        raise NotFound(f"job {job['id']} has no work.duckdb yet")
    return path


def try_expression(job_id: int, field: str, expression: str) -> dict[str, Any]:
    """Repair's centerpiece (design §6.2): run a candidate mapping expression against
    this job's real, already-imported table — every row, not just the ones that
    failed — and report how many now pass the target field's regex. Makes "must still
    hold for the old rows" mechanical rather than a prompt instruction.

    Runs over `kept`, the same table `mapper.build_select` reads: a repair is a new
    mapping expression, and `kept` is what a mapping expression is written against.
    """
    job = job_service.get(job_id)
    work_db = _work_db(job)

    with connection.read() as conn:
        row = conn.execute(
            "SELECT mf.dtype, mf.regex, mf.required FROM master_fields mf "
            "JOIN input_schemas s ON s.master_schema_id = mf.master_schema_id "
            "WHERE s.id = ? AND mf.name = ?",
            (job["input_schema_id"], field),
        ).fetchone()
    if row is None:
        raise NotFound(f"{field!r} is not an output field for job {job_id}")
    dtype = row["dtype"] or "VARCHAR"
    regex, required = row["regex"], bool(row["required"])

    expr = (expression or "").strip()
    empty_result = {"parses": False, "rows_total": 0, "rows_pass": 0, "rows_fail": 0, "failures": []}
    if not expr:
        return {**empty_result, "error": "expression is empty"}
    if ";" in expr:
        return {**empty_result, "error": "expression may not contain ';'"}

    out = f"CAST(({expr}) AS {dtype})"
    checks = []
    if required:
        checks.append(f"{out} IS NULL")
    if regex:
        checks.append(
            f"({out} IS NOT NULL AND NOT regexp_matches(CAST({out} AS VARCHAR), {_literal(regex)}))"
        )
    fail_predicate = " OR ".join(checks) if checks else "FALSE"

    import duckdb

    con = duckdb.connect(str(work_db), read_only=True)
    try:
        try:
            total = con.execute(f"SELECT COUNT(*) FROM {precondition.KEPT_VIEW}").fetchone()[0]
            failed = con.execute(
                f"SELECT COUNT(*) FROM {precondition.KEPT_VIEW} WHERE {fail_predicate}"
            ).fetchone()[0]
        except Exception as exc:
            return {**empty_result, "error": first_line(exc)}

        failures = [
            "NULL" if r[0] is None else str(r[0])
            for r in con.execute(
                f"SELECT CAST({out} AS VARCHAR) FROM {precondition.KEPT_VIEW} "
                f"WHERE {fail_predicate} LIMIT {SAMPLE_FAILURES}"
            ).fetchall()
        ]
    finally:
        con.close()

    return {
        "parses": True,
        "error": None,
        "rows_total": total,
        "rows_pass": total - failed,
        "rows_fail": failed,
        "failures": failures,
    }


def peek_rows(job_id: int, columns: list[str], where: str = "", limit: int = 10) -> list[dict[str, Any]]:
    """The raw source behind a set of failing rows (design §6.3) — a deliberate,
    bounded exception to "samples only": only the columns the failing expression
    references, only for the job currently interrupted, and capped at
    `PEEK_ROWS_MAX` regardless of what the caller asks for."""
    job = job_service.get(job_id)
    work_db = _work_db(job)

    if not columns:
        raise Invalid("at least one column is required")
    where_clause = (where or "").strip() or "TRUE"
    if ";" in where_clause:
        raise Invalid("where clause may not contain ';'")
    capped = max(1, min(int(limit), PEEK_ROWS_MAX))
    select_cols = ", ".join(_ident(c) for c in columns)

    import duckdb

    con = duckdb.connect(str(work_db), read_only=True)
    try:
        try:
            result = con.execute(
                f"SELECT {select_cols} FROM {precondition.KEPT_VIEW} "
                f"WHERE ({where_clause}) LIMIT {capped}"
            )
            rows = result.fetchall()
            colnames = [d[0] for d in result.description]
        except Exception as exc:
            raise Invalid(first_line(exc)) from exc
    finally:
        con.close()

    return [dict(zip(colnames, row)) for row in rows]


def resniff_file(job_id: int) -> dict[str, Any]:
    """A deterministic re-measurement of this job's real file (design §6.4). For a
    delimiter, encoding or column-count fix, the right value is not a judgment call —
    it is something `fingerprint.sniff` already knows how to read. The agent's job is
    diagnosing *that* the property is wrong; this tool removes the guess at what it
    should be instead."""
    job = job_service.get(job_id)
    path = Path(job["input_path"])
    if not path.exists():
        raise NotFound(f"job {job_id}'s input file no longer exists on disk")

    try:
        fp = fingerprint.sniff(path)
    except fingerprint.UnreadableFile as exc:
        raise Invalid(str(exc)) from exc
    return {**fp, "job_id": job_id, "description": fingerprint.describe(fp)}


def get_attempts(job_id: int, issue_key: str) -> list[dict[str, Any]]:
    """What has already been tried on this issue (design §6.1) — stops the agent
    repeating a theory already tried and marked failed. Existence of the job is
    checked first so a typo'd job_id 404s rather than reading back an empty list."""
    job_service.get(job_id)
    with connection.read() as conn:
        rows = conn.execute(
            "SELECT attempt_no, new_value, outcome, rationale FROM ai_interventions "
            "WHERE job_id = ? AND issue_key = ? ORDER BY attempt_no",
            (job_id, issue_key),
        ).fetchall()
    return [dict(r) for r in rows]
