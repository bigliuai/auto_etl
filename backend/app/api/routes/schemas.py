"""Schema REST (§4): master schemas, input schemas, mappings, and the commit gate.

The agent-facing halves of §4's surface — `draft-from-file`, `regenerate` — are not
here. `POST /schemas/input/from-file` is their deterministic sibling: it fills in
everything a fingerprint already knows and leaves the expressions blank, so the schema
slice is usable and testable before a model is wired up.

Every mutation takes the signed-in user, because §3.6–§3.10 record `created_by`,
`committed_by`, and `last_edited_by`, and the audit story is worth less when half its
rows say "system".
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from ...models.schemas import (
    CheckRequest,
    CheckResponse,
    InputSchemaFromFile,
    InputSchemaOut,
    InputSchemaPatch,
    MappingIn,
    MasterSchemaIn,
    MasterSchemaOut,
    MasterSchemaPatch,
)
from ...services import schema_service
from .auth import current_user

router = APIRouter(prefix="/schemas", tags=["schemas"])
mappings_router = APIRouter(prefix="/mappings", tags=["schemas"])


def _http(exc: schema_service.SchemaError) -> HTTPException:
    """One mapping, so every schema route agrees on what a refusal means.

    A missing resource is 404, an archived/frozen state is 409, and everything else is
    a malformed or invalid request. Required mapping gaps are warnings, not errors.
    """
    if isinstance(exc, schema_service.NotFound):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, schema_service.NotEditable):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# ------------------------------------------------------------- master schemas


@router.get("/master", response_model=list[MasterSchemaOut])
def list_masters(
    schema_status: str | None = Query(default=None, alias="status"),
    _user: dict[str, Any] = Depends(current_user),
) -> list[MasterSchemaOut]:
    return [
        MasterSchemaOut.from_row(row, row["fields"])
        for row in schema_service.list_masters(schema_status)
    ]


@router.post("/master", response_model=MasterSchemaOut, status_code=status.HTTP_201_CREATED)
def create_master(
    body: MasterSchemaIn, user: dict[str, Any] = Depends(current_user)
) -> MasterSchemaOut:
    try:
        row = schema_service.create_master(
            body.name, body.description, [f.model_dump() for f in body.fields], user=user
        )
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return MasterSchemaOut.from_row(row, row["fields"])


@router.get("/master/{master_id}", response_model=MasterSchemaOut)
def get_master(
    master_id: int, _user: dict[str, Any] = Depends(current_user)
) -> MasterSchemaOut:
    try:
        row = schema_service.get_master(master_id)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return MasterSchemaOut.from_row(row, row["fields"])


@router.patch("/master/{master_id}", response_model=MasterSchemaOut)
def update_master(
    master_id: int, body: MasterSchemaPatch, user: dict[str, Any] = Depends(current_user)
) -> MasterSchemaOut:
    patch = body.model_dump(exclude_unset=True)
    if patch.get("fields") is not None:
        patch["fields"] = [dict(f) for f in patch["fields"]]
    try:
        row = schema_service.update_master(master_id, patch, user=user)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return MasterSchemaOut.from_row(row, row["fields"])


@router.post("/master/{master_id}/commit", response_model=MasterSchemaOut)
def commit_master(
    master_id: int, user: dict[str, Any] = Depends(current_user)
) -> MasterSchemaOut:
    """Freeze it. Only committed masters are selectable as a mapping target (§3.6)."""
    try:
        row = schema_service.commit_master(master_id, user=user)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return MasterSchemaOut.from_row(row, row["fields"])


# response_model=None is required, not decorative: FastAPI infers the model from the
# `-> None` return annotation, and a 204 may carry no body at all.
@router.post("/master/{master_id}/uncommit", response_model=MasterSchemaOut)
def uncommit_master(
    master_id: int, user: dict[str, Any] = Depends(current_user)
) -> MasterSchemaOut:
    """Put a committed master back into draft so it can be corrected (§3.6).

    Refused while any input schema maps into it — that is what keeps "frozen" meaningful
    for the masters that are actually load-bearing. Saving an edit does this implicitly;
    this endpoint is for reverting without editing.
    """
    try:
        row = schema_service.uncommit_master(master_id, user=user)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return MasterSchemaOut.from_row(row, row["fields"])


@router.delete("/master/{master_id}", status_code=status.HTTP_204_NO_CONTENT,
               response_class=Response, response_model=None)
def delete_master(master_id: int, user: dict[str, Any] = Depends(current_user)) -> None:
    try:
        schema_service.delete_master(master_id, user=user)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc


# -------------------------------------------------------------- input schemas


@router.get("/input", response_model=list[InputSchemaOut])
def list_inputs(
    schema_status: str | None = Query(default=None, alias="status"),
    vendor: str | None = Query(default=None),
    _user: dict[str, Any] = Depends(current_user),
) -> list[InputSchemaOut]:
    """The list view. Fields and mappings are omitted here on purpose — the Studio
    fetches one schema at a time, and a list of 40 grids is a slow page."""
    return [InputSchemaOut.from_row(row) for row in schema_service.list_inputs(schema_status, vendor)]


@router.post("/input/from-file", response_model=InputSchemaOut,
             status_code=status.HTTP_201_CREATED)
def create_input_from_file(
    body: InputSchemaFromFile, user: dict[str, Any] = Depends(current_user)
) -> InputSchemaOut:
    """Draft an input schema from a file already in the inbox. Deterministic: every
    parse setting comes from that file's fingerprint (§3.5, §3.8)."""
    try:
        row = schema_service.create_input_from_file(
            body.file_id, body.vendor, body.master_schema_id, user=user
        )
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return InputSchemaOut.from_row(row, row["fields"], row["mappings"])


@router.get("/input/{schema_id}", response_model=InputSchemaOut)
def get_input(
    schema_id: int, _user: dict[str, Any] = Depends(current_user)
) -> InputSchemaOut:
    try:
        row = schema_service.get_input(schema_id)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return InputSchemaOut.from_row(row, row["fields"], row["mappings"])


@router.patch("/input/{schema_id}", response_model=InputSchemaOut)
def update_input(
    schema_id: int, body: InputSchemaPatch, user: dict[str, Any] = Depends(current_user)
) -> InputSchemaOut:
    try:
        patch = body.model_dump(exclude_unset=True)
        if patch.get("fields") is not None:
            patch["fields"] = [dict(field) for field in patch["fields"]]
        row = schema_service.update_input(
            schema_id, patch, user=user
        )
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return InputSchemaOut.from_row(row, row["fields"], row["mappings"])


@router.put("/input/{schema_id}/mappings/{master_field_id}", response_model=InputSchemaOut)
def set_mapping(
    schema_id: int,
    master_field_id: int,
    body: MappingIn,
    user: dict[str, Any] = Depends(current_user),
) -> InputSchemaOut:
    """Save one grid cell. Returns the whole schema because saving a mapping changes
    the commit gate, and the Studio's commit button reads it."""
    try:
        row = schema_service.set_mapping(
            schema_id, master_field_id, body.model_dump(exclude_unset=True), user=user
        )
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return InputSchemaOut.from_row(row, row["fields"], row["mappings"])


@router.get("/input/{schema_id}/gate")
def commit_gate(
    schema_id: int, _user: dict[str, Any] = Depends(current_user)
) -> dict[str, Any]:
    """Required mapping gaps to show as warnings. Commit remains available."""
    try:
        blocking = schema_service.commit_gate(schema_id)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return {"can_commit": True, "blocking": blocking}


@router.post("/input/{schema_id}/commit", response_model=InputSchemaOut)
def commit_input(
    schema_id: int, user: dict[str, Any] = Depends(current_user)
) -> InputSchemaOut:
    """Gate, version, `system_name` — after this the matcher can match against it."""
    try:
        row = schema_service.commit_input(schema_id, user=user)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return InputSchemaOut.from_row(row, row["fields"], row["mappings"])


@router.delete("/input/{schema_id}", status_code=status.HTTP_204_NO_CONTENT,
               response_class=Response, response_model=None)
def delete_input(schema_id: int, user: dict[str, Any] = Depends(current_user)) -> None:
    try:
        schema_service.delete_input(schema_id, user=user)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc


# --------------------------------------------------------------------- checks


@mappings_router.post("/check", response_model=CheckResponse)
def check(body: CheckRequest, _user: dict[str, Any] = Depends(current_user)) -> CheckResponse:
    """Syntax-check one expression, and when the schema has a sample file, evaluate it
    over row 1 (§4). Stores nothing — the Studio calls this while you type."""
    try:
        result = schema_service.check(body.input_schema_id, body.expression, body.kind)
    except schema_service.SchemaError as exc:
        raise _http(exc) from exc
    return CheckResponse(ok=result.ok, error=result.error, preview=result.preview)
