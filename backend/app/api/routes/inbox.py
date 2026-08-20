"""POST /inbox/add — register a file, or a folder of files, in place (§3.5, §4).

Also GET /fs/list, the server-side directory listing §2.1's picker browses. Both are
bounded by config.INGEST_ROOTS. Nothing here copies bytes.

There is deliberately no upload endpoint. A native file dialog can only hand JavaScript
bytes — the HTML spec substitutes a literal "C:\\fakepath\\" for the real path — so
accepting one would mean copying a file from the GB10 to itself. The server-side browser
is what makes "no copies" achievable, and it is the only way in.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from ...models.inbox import AddRequest, AddResult, DirListingOut, InboxFileOut
from ...services import intake
from .auth import current_user

router = APIRouter(prefix="/inbox", tags=["inbox"])
fs_router = APIRouter(prefix="/fs", tags=["inbox"])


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
        added=[InboxFileOut.from_row(r) for r in result["added"]],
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
    return [InboxFileOut.from_row(dict(r)) for r in rows]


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
