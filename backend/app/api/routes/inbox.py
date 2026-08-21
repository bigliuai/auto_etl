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

from ...models.inbox import (
    AddRequest,
    AddResult,
    AttachRequest,
    DirListingOut,
    InboxFileOut,
)
from ...models.schemas import InputSchemaOut
from ...services import fingerprint, intake, schema_service
from .auth import current_user

router = APIRouter(prefix="/inbox", tags=["inbox"])
fs_router = APIRouter(prefix="/fs", tags=["inbox"])


def _schema_http(exc: schema_service.SchemaError) -> HTTPException:
    """Attach is an inbox route that fails for schema reasons, so it borrows the schema
    router's mapping rather than inventing a second one: missing is 404, a draft or
    archived schema is 409, a file that does not fit is 400."""
    if isinstance(exc, schema_service.NotFound):
        code = status.HTTP_404_NOT_FOUND
    elif isinstance(exc, schema_service.NotEditable):
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_400_BAD_REQUEST
    return HTTPException(status_code=code, detail=str(exc))


def _http(exc: intake.IntakeError) -> HTTPException:
    """One mapping, so /fs/list and /inbox/add can never disagree about what a
    rejected path means."""
    if isinstance(exc, intake.PathNotAllowed):
        code = status.HTTP_403_FORBIDDEN
    elif isinstance(exc, (intake.PathNotFound, intake.InboxFileNotFound)):
        code = status.HTTP_404_NOT_FOUND
    else:                                   # TooManyFiles, and anything added later
        code = status.HTTP_400_BAD_REQUEST
    return HTTPException(status_code=code, detail=str(exc))


@fs_router.get("/list", response_model=DirListingOut)
def list_dir(
    path: str | None = Query(default=None, description="absolute path; defaults to the first ingest root"),
    _user: dict[str, Any] = Depends(current_user),
) -> DirListingOut:
    """Browse the server's own filesystem — the picker's only way to learn a real path,
    since the browser will never hand one to JavaScript (§4)."""
    try:
        return DirListingOut(**intake.list_dir(path))
    except intake.IntakeError as exc:
        raise _http(exc) from exc


@router.post("/add", response_model=AddResult, status_code=status.HTTP_201_CREATED)
def add(body: AddRequest, user: dict[str, Any] = Depends(current_user)) -> AddResult:
    """Register one file, or every file in a folder. Re-adding is a no-op per file:
    `duplicates` carries what was already known, `added` only what is new."""
    try:
        result = intake.add(body.path, recursive=body.recursive, user=user)
    except intake.IntakeError as exc:
        raise _http(exc) from exc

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

    conn = connection.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM inbox_files ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    finally:
        conn.close()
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
    try:
        row = schema_service.attach_file(
            file_id, body.input_schema_id, body.add_pattern, user=user
        )
    except schema_service.SchemaError as exc:
        raise _schema_http(exc) from exc
    return InputSchemaOut.from_row(row, row["fields"], row["mappings"])


@router.delete("/files/{file_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_file(
    file_id: int, user: dict[str, Any] = Depends(current_user)
) -> Response:
    """Remove the inbox record and generated sample; leave the source file and schemas."""
    try:
        intake.delete(file_id, user=user)
    except intake.IntakeError as exc:
        raise _http(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
