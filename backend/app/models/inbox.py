"""Pydantic models for inbox files and fingerprints (§3.5).

`FingerprintOut` is the §3.5 sniff verbatim rather than a loose dict, because the same
eight keys are the structural half of the two-factor match, the Schema Studio's
"detected format" line, and part of the draft agent's context — three consumers that
should fail loudly rather than read a typo'd key as None.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field, field_validator


class FingerprintOut(BaseModel):
    ext: str
    delimiter: str | None = None
    ncols: int | None = None
    has_header: bool = False
    row_width: int | None = None
    encoding: str | None = None
    header_hash: str | None = None
    first_row_len: int | None = None


class InboxFileOut(BaseModel):
    """One row of §3.5. `path` points at a file this system does not own."""

    id: int
    path: str
    original_filename: str
    content_hash: str
    size_bytes: int
    received_at: str
    status: str
    sample_path: str | None = None
    fingerprint: FingerprintOut | None = None
    match_method: str | None = None
    match_confidence: float | None = None      # NULL for a deterministic match (§3.5)
    input_schema_id: int | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "InboxFileOut":
        raw = row.get("fingerprint_json")
        return cls(
            id=row["id"],
            path=row["path"],
            original_filename=row["original_filename"],
            content_hash=row["content_hash"],
            size_bytes=row["size_bytes"],
            received_at=row["received_at"],
            status=row["status"],
            sample_path=row.get("sample_path"),
            fingerprint=FingerprintOut(**json.loads(raw)) if raw else None,
            match_method=row.get("match_method"),
            match_confidence=row.get("match_confidence"),
            input_schema_id=row.get("input_schema_id"),
        )


class AddRequest(BaseModel):
    """`recursive` only means anything when `path` is a directory."""

    path: str = Field(min_length=1)
    recursive: bool = False

    @field_validator("path")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("path is required")
        return v


class DuplicateOut(BaseModel):
    path: str
    existing_file_id: int


class RejectedOut(BaseModel):
    path: str
    file_id: int | None = None
    reason: str


class AddResult(BaseModel):
    """What one add did. `duplicates` is the normal answer for a re-added folder, not
    an error — only the new files insert (§4)."""

    source_path: str
    scanned: int
    added: list[InboxFileOut]
    duplicates: list[DuplicateOut]
    rejected: list[RejectedOut]


# ---------------------------------------------------------------- browsing


class DirEntryOut(BaseModel):
    name: str
    path: str


class FileEntryOut(BaseModel):
    name: str
    path: str
    size_bytes: int
    modified_at: str


class DirListingOut(BaseModel):
    """One directory, as §2.1's picker renders it. `parent` is null at a root, which is
    what stops the picker walking above INGEST_ROOTS."""

    path: str
    parent: str | None
    roots: list[str]
    dirs: list[DirEntryOut]
    files: list[FileEntryOut]
