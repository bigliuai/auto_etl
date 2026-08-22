"""Backing logic for the agent tool surface that isn't already owned by another
service (design §7): `read_sample`, `test_filename_pattern`, and `write_proposal`,
the only write channel. `list_masters`, `get_master`, `check_expression` and
`preview_expression` need no wrapper here — the routes call `schema_service`
directly, unchanged, tool or not.

Reuses `schema_service`'s `NotFound`/`Invalid` rather than a second exception
family: the route-level translation in `api/errors.py` already knows what those two
mean, and a third meaning for "not found" is not worth inventing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..core import clock
from ..db import connection, mongo
from ..models.enums import EventActor, EventObjectType, EventVerb
from ..models.proposals import PROPOSAL_SCHEMAS
from . import event_service
from .schema_service import Invalid, NotFound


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


def write_proposal(task: str, body: dict[str, Any]) -> dict[str, Any]:
    """The only write channel (design §4.2, §6, §7). Validates `body` against the
    task's strict proposal schema and upserts into MongoDB. A proposal that fails
    validation raises `pydantic.ValidationError` — a failed attempt for the caller
    to revise, never a stored document.

    Also the structured-output mechanism for `bridge` mode: OpenClaw's Gateway
    ignores `response_format`, so this is the single tool call a model is forced
    into, and its validation error is what lets a model correct itself in-loop.
    """
    schema_cls = PROPOSAL_SCHEMAS.get(task)
    if schema_cls is None:
        raise Invalid(f"unknown task {task!r}")

    proposal = schema_cls.model_validate(body)  # raises pydantic.ValidationError
    key = _proposal_key(task, proposal)
    doc = proposal.model_dump()
    now = clock.iso_now()

    mongo.proposals_collection().update_one(
        {"task": task, "key": key},
        {"$set": {**doc, "task": task, "key": key, "updated_at": now},
         "$setOnInsert": {"created_at": now}},
        upsert=True,
    )

    with connection.transaction() as conn:
        event_service.record(
            conn,
            actor=EventActor.AGENT,
            verb=EventVerb.PROPOSED,
            object_type=_OBJECT_TYPE[task],
            object_id=_object_id(task, proposal),
            summary=f"agent proposed a {task} fix" if task == "repair"
            else f"agent proposed {task}: {proposal.rationale.splitlines()[0][:120]}",
            detail={"task": task, "key": key},
        )
    return {"task": task, "key": key}


def get_proposal(task: str, key: str) -> dict[str, Any] | None:
    """Read one proposal back by task and key."""
    doc = mongo.proposals_collection().find_one(
        {"task": task, "key": key}, {"_id": 0}
    )
    return dict(doc) if doc else None


def list_proposals(task: str | None = None) -> list[dict[str, Any]]:
    """List proposals, optionally filtered by task type."""
    query: dict[str, Any] = {"task": task} if task else {}
    return [
        {k: v for k, v in doc.items() if k != "_id"}
        for doc in mongo.proposals_collection().find(query).sort("updated_at", -1)
    ]
