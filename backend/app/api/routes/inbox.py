"""POST /inbox/add — register a file, or a folder of files, in place (§3.5, §4).

Also GET /fs/list, the server-side directory listing §2.1's picker browses. Both are
bounded by config.INGEST_ROOTS. Nothing here copies bytes.

There is deliberately no upload endpoint. A native file dialog can only hand JavaScript
bytes — the HTML spec substitutes a literal "C:\\fakepath\\" for the real path — so
accepting one would mean copying a file from the GB10 to itself. The server-side browser
is what makes "no copies" achievable, and it is the only way in.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from ...agent import bridge
from ...core import config
from ...db import connection
from ...models.inbox import (
    AddRequest,
    AddResult,
    AttachRequest,
    DirListingOut,
    InboxFileOut,
)
from ...models.proposals import IdentifyProposal
from ...models.schemas import InputSchemaOut
from ...services import fingerprint, intake, schema_service
from .auth import current_user

router = APIRouter(prefix="/inbox", tags=["inbox"])
fs_router = APIRouter(prefix="/fs", tags=["inbox"])


@fs_router.get("/list", response_model=DirListingOut)
def list_dir(
    path: str | None = Query(default=None, description="absolute path; defaults to the first ingest root"),
    _user: dict[str, Any] = Depends(current_user),
) -> DirListingOut:
    """Browse the server's own filesystem — the picker's only way to learn a real path,
    since the browser will never hand one to JavaScript (§4)."""
    return DirListingOut(**intake.list_dir(path))


@router.post("/add", response_model=AddResult, status_code=status.HTTP_201_CREATED)
def add(body: AddRequest, user: dict[str, Any] = Depends(current_user)) -> AddResult:
    """Register one file, or every file in a folder. Re-adding is a no-op per file:
    `duplicates` carries what was already known, `added` only what is new."""
    result = intake.add(body.path, recursive=body.recursive, user=user)

    return AddResult(
        source_path=result["source_path"],
        scanned=result["scanned"],
        added=[_out(r) for r in result["added"]],
        duplicates=result["duplicates"],
        rejected=result["rejected"],
    )


@router.get("/files", response_model=list[InboxFileOut])
def list_files(
    limit: int = Query(default=50, ge=1, le=200),
    _user: dict[str, Any] = Depends(current_user),
) -> list[InboxFileOut]:
    """Everything added so far, newest first — what the Studio's file list and the
    draft-from-file picker resolve against (§3.5)."""
    from ...db import connection

    with connection.read() as conn:
        rows = conn.execute(
            "SELECT * FROM inbox_files ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [_out(dict(r)) for r in rows]


def _out(row: dict[str, Any]) -> InboxFileOut:
    """The one place this module turns an inbox row into a response.

    Two of the fields are derived rather than stored — the pattern this filename
    generalises to, and the structural factor the attach dialog filters schemas by —
    and deriving them at one call site but not the other is exactly the bug that
    shipped: `/inbox/files` carried them, `/inbox/add` returned nulls, and a file
    attached right after adding looked readable by no schema at all.

    Derived rather than stored because both are pure functions of columns already on
    the row. Storing them would mean two more things to keep in step with a file that
    can be re-fingerprinted at any time.
    """
    raw = row.get("fingerprint_json")
    fp = json.loads(raw) if raw else None
    row["suggested_filename_pattern"] = schema_service.suggest_filename_pattern(
        row["original_filename"]
    )
    row["structure_fingerprint"] = (
        fingerprint.structure_fingerprint(fp) if fp else None
    )
    row["format_summary"] = fingerprint.describe(fp) if fp else None
    return InboxFileOut.from_row(row)


@router.post("/files/{file_id}/attach", response_model=InputSchemaOut)
def attach_file(
    file_id: int, body: AttachRequest, user: dict[str, Any] = Depends(current_user)
) -> InputSchemaOut:
    """Match a file to a committed schema by hand, optionally teaching the schema the
    naming rule that would have claimed it (§3.5's `match_method='human'`).

    Returns the schema rather than the file: the caller already knows which file it
    attached, and the updated pattern list is the part it needs to render.
    """
    row = schema_service.attach_file(
        file_id, body.input_schema_id, body.add_pattern, user=user
    )
    return InputSchemaOut.from_row(row, row["fields"], row["mappings"])


@router.post("/files/{file_id}/identify", response_model=IdentifyProposal)
def identify_file(
    file_id: int, _user: dict[str, Any] = Depends(current_user)
) -> IdentifyProposal:
    """Run the `identify` agent on a file the deterministic matcher couldn't place
    (agent-design_v1 §3, §4) — the manual trigger for the flowchart's "zero" branch,
    since a 1-2 minute model call has no business running inline inside `/inbox/add`.

    Returns the proposal for the caller to show a human; nothing here writes it into
    a real input schema yet — `write_identify_proposal` already wrote the validated
    proposal to `data/proposals/identify/`, and `POST .../identify-proposal/commit`
    is the separate, explicit action that turns a reviewed one into a real draft.
    """
    with connection.read() as conn:
        row = conn.execute(
            "SELECT id, input_schema_id FROM inbox_files WHERE id = ?", (file_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"file {file_id} does not exist")
    if row["input_schema_id"] is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"file {file_id} already matches an input schema — identify is for "
            f"files the deterministic matcher couldn't place",
        )

    try:
        proposal = bridge.run("identify", {"file_id": file_id})
    except bridge.BridgeError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return IdentifyProposal.model_validate(proposal)


@router.get("/files/{file_id}/identify-proposal", response_model=IdentifyProposal)
def get_identify_proposal(
    file_id: int, _user: dict[str, Any] = Depends(current_user)
) -> IdentifyProposal:
    """Read back a proposal `identify` already wrote, without running the agent
    again — a page reload after `POST .../identify` shouldn't cost another 1-2
    minutes just to show what it already said."""
    path = config.PROPOSALS_DIR / "identify" / f"file-{file_id}.json"
    if not path.exists():
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"no pending identify proposal for file {file_id}"
        )
    return IdentifyProposal.model_validate_json(path.read_text())


@router.post("/files/{file_id}/identify-proposal/commit", response_model=InputSchemaOut)
def commit_identify_proposal(
    file_id: int, body: IdentifyProposal, user: dict[str, Any] = Depends(current_user)
) -> InputSchemaOut:
    """Turn a human-reviewed (and possibly edited) `identify` proposal into a real
    draft input schema — the deterministic path `create_input_from_file` already
    takes, plus the alignment's `source_fields_json` (§9). Everything else about the
    resulting draft — mapping expressions included — is edited the normal way, in
    Schema Studio; this only gets it into the studio at all.
    """
    if body.file_id != file_id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"proposal is for file {body.file_id}, not {file_id}",
        )
    row = schema_service.commit_identify_proposal(
        body.model_dump(mode="json"), user=user
    )
    return InputSchemaOut.from_row(row, row["fields"], row["mappings"])


@router.delete("/files/{file_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_file(
    file_id: int, user: dict[str, Any] = Depends(current_user)
) -> Response:
    """Remove the inbox record and generated sample; leave the source file and schemas."""
    intake.delete(file_id, user=user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
