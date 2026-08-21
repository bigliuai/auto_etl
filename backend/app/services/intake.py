"""Add a file, or every file in a folder, by path — no copies (§4).

Per file: sha256 (UNIQUE ux_inbox_hash makes a re-add a no-op), fingerprint the first
KB, then the three-factor match: filename_pattern, structure_fingerprint, and
file_format must all agree (§3.8). Exactly one match => create a job; zero or ambiguous
=> triage/draft agent.

One file, one job, always. A folder of N files is N independent jobs, so one bad file
cannot take the rest down with it.

Job creation arrives with the ETL slice — `jobs` does not exist yet, so a matched file
stops at `matched` and an unmatched one stops at `fingerprinted` with
`match_method='none'`, waiting for the draft agent rather than pretending to run.

Every path from the outside world goes through `resolve()` first. The ETL engine runs
in-process, outside the OpenShell sandbox (§5), so INGEST_ROOTS is the only thing
standing between this endpoint and an arbitrary-file-read API.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from ..core import config
from ..db import connection
from ..models.enums import EventActor, EventObjectType, EventVerb, InboxFileStatus
from . import event_service, fingerprint, schema_service

HASH_CHUNK = 1024 * 1024


class IntakeError(Exception):
    """Base for anything the routes turn into a 4xx."""


class PathNotAllowed(IntakeError):
    pass


class PathNotFound(IntakeError):
    pass


class InboxFileNotFound(IntakeError):
    pass


class TooManyFiles(IntakeError):
    pass


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- path safety


def roots() -> list[Path]:
    return [Path(r).expanduser().resolve() for r in config.INGEST_ROOTS]


def _is_own_state(path: Path) -> bool:
    """Is this the application's own state rather than someone's data?

    Structural, not cosmetic: data/samples holds a head copy written by *this* function,
    so ingesting it makes intake feed on its own output. app.db's -wal/-shm sidecars make
    that unbounded — they change on every write, so each pass hashes differently and
    inserts a new row forever. Enforced here rather than left to INGEST_ROOTS, because a
    root wide enough to include these is a configuration someone will eventually try.
    """
    managed = (config.SAMPLES_DIR, config.RUNS_DIR, config.PROPOSALS_DIR)
    for directory in managed:
        resolved = Path(directory).expanduser().resolve()
        if path == resolved or path.is_relative_to(resolved):
            return True
    db = Path(config.DB_PATH).expanduser().resolve()
    return path == db or path.name.startswith(f"{db.name}-")   # app.db-wal, app.db-shm


def resolve(raw: str) -> Path:
    """Absolute, symlinks followed, and provably inside an ingest root.

    Resolution happens *before* the containment test on purpose: a symlink sitting in
    an allowed folder and pointing at /etc/shadow passes a string-prefix check and
    fails this one.
    """
    if not raw or not raw.strip():
        raise PathNotAllowed("no path given")

    candidate = Path(raw.strip()).expanduser()
    if not candidate.is_absolute():
        raise PathNotAllowed("path must be absolute")

    resolved = candidate.resolve()
    if _is_own_state(resolved):
        raise PathNotAllowed(f"{resolved} is AutoETL's own state, not input data")
    for root in roots():
        if resolved == root or resolved.is_relative_to(root):
            return resolved
    raise PathNotAllowed(f"{resolved} is outside the configured ingest roots")


# ---------------------------------------------------------------- browsing


def list_dir(raw: str | None) -> dict[str, Any]:
    """One directory's contents, for §2.1's picker. Defaults to the first ingest root.

    Dotfiles are hidden: .DS_Store and .git would otherwise be most of what a picker
    shows, and neither is ever the file someone meant to ingest.
    """
    allowed = roots()
    target = resolve(raw) if raw else allowed[0]

    if not target.exists():
        raise PathNotFound(f"{target} does not exist")
    if not target.is_dir():
        raise PathNotFound(f"{target} is not a directory")

    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
        if entry.name.startswith(".") or _is_own_state(entry.resolve()):
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue                        # vanished or unreadable mid-listing
        if entry.is_dir():
            dirs.append({"name": entry.name, "path": str(entry)})
        elif entry.is_file():
            files.append(
                {
                    "name": entry.name,
                    "path": str(entry),
                    "size_bytes": stat.st_size,
                    "modified_at": datetime.fromtimestamp(
                        stat.st_mtime, timezone.utc
                    ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )

    # Only offer "up" while it stays inside a root, so the picker cannot walk out.
    parent: str | None = None
    if target not in allowed:
        try:
            parent = str(resolve(str(target.parent)))
        except PathNotAllowed:
            parent = None

    return {
        "path": str(target),
        "parent": parent,
        "roots": [str(r) for r in allowed],
        "dirs": dirs,
        "files": files,
    }


# ---------------------------------------------------------------- adding


def _iter_files(target: Path, recursive: bool) -> Iterator[Path]:
    walk = target.rglob("*") if recursive else target.glob("*")
    for p in sorted(walk):
        if not p.is_file():
            continue
        if any(part.startswith(".") for part in p.relative_to(target).parts):
            continue
        if _is_own_state(p.resolve()):
            continue
        yield p


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(HASH_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _existing_id(conn: sqlite3.Connection, content_hash: str) -> int | None:
    row = conn.execute(
        "SELECT id FROM inbox_files WHERE content_hash = ?", (content_hash,)
    ).fetchone()
    return int(row["id"]) if row else None


def _add_one(path: Path, user: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    """Ingest one file. Returns (outcome, payload) where outcome is
    'added' | 'duplicate' | 'rejected'. Never raises for per-file problems — one
    unreadable file in a folder of fifty must not abort the other forty-nine."""
    try:
        content_hash = _sha256(path)
        size_bytes = path.stat().st_size
    except OSError as exc:
        return "rejected", {"path": str(path), "reason": f"unreadable: {exc}"}

    with connection.transaction() as conn:
        dup_id = _existing_id(conn, content_hash)
        if dup_id is not None:
            # No second row: ux_inbox_hash forbids one, and the existing row is the
            # thing a rerun should attach to anyway (§3.5, "Run anyway").
            return "duplicate", {"path": str(path), "existing_file_id": dup_id}

        cur = conn.execute(
            "INSERT INTO inbox_files (path, original_filename, content_hash, size_bytes, "
            "received_at, status) VALUES (?, ?, ?, ?, ?, ?)",
            (
                str(path),
                path.name,
                content_hash,
                size_bytes,
                _iso_now(),
                InboxFileStatus.RECEIVED.value,
            ),
        )
        file_id = int(cur.lastrowid)

        try:
            fp = fingerprint.sniff(path)
            sample_path = fingerprint.write_sample(file_id, path, fp)
        except fingerprint.UnreadableFile as exc:
            conn.execute(
                "UPDATE inbox_files SET status = ? WHERE id = ?",
                (InboxFileStatus.REJECTED.value, file_id),
            )
            event_service.record(
                conn,
                actor=EventActor.USER if user else EventActor.SYSTEM,
                actor_user_id=user["id"] if user else None,
                verb=EventVerb.CREATED,
                object_type=EventObjectType.FILE,
                object_id=file_id,
                summary=f"{_who(user)} added {path.name} — rejected: {exc}",
                detail={"path": str(path), "reason": str(exc)},
            )
            return "rejected", {"path": str(path), "file_id": file_id, "reason": str(exc)}

        conn.execute(
            "UPDATE inbox_files SET status = ?, fingerprint_json = ?, sample_path = ? "
            "WHERE id = ?",
            (
                InboxFileStatus.FINGERPRINTED.value,
                json.dumps(fp),
                str(sample_path),
                file_id,
            ),
        )
        # The match runs inside the same transaction as the insert: a file that is
        # `fingerprinted` in one connection and `matched` in another never exists.
        schema, candidates = schema_service.find_match(conn, path.name, fp)
        schema_service.record_match(conn, file_id, schema, candidates)

        event_service.record(
            conn,
            actor=EventActor.USER if user else EventActor.SYSTEM,
            actor_user_id=user["id"] if user else None,
            verb=EventVerb.CREATED,
            object_type=EventObjectType.FILE,
            object_id=file_id,
            summary=f"{_who(user)} added {path.name} — {_describe(fp)}",
            detail={"path": str(path), "fingerprint": fp},
        )
        if schema is not None:
            # Its own event, not a clause in the one above: §2.1 renders a match as a
            # card of its own, and §3.14 keeps a `matched` verb for exactly this.
            event_service.record(
                conn,
                actor=EventActor.SYSTEM,
                verb=EventVerb.MATCHED,
                object_type=EventObjectType.FILE,
                object_id=file_id,
                summary=f"{path.name} matched {schema['system_name']}",
                detail={"input_schema_id": schema["id"],
                        "match_method": "pattern+structure"},
            )
        elif len(candidates) > 1:
            # Ambiguity is a finding, not silence. Two committed schemas claiming one
            # file is a schema-design problem someone has to see.
            event_service.record(
                conn,
                actor=EventActor.SYSTEM,
                verb=EventVerb.CREATED,
                object_type=EventObjectType.FILE,
                object_id=file_id,
                summary=(
                    f"{path.name} matched {len(candidates)} schemas — needs triage"
                ),
                detail={"candidates": [c["system_name"] for c in candidates]},
            )

        row = dict(conn.execute("SELECT * FROM inbox_files WHERE id = ?", (file_id,)).fetchone())

    return "added", row


def _who(user: dict[str, Any] | None) -> str:
    if not user:
        return "system"
    return user.get("display_name") or user["email"].split("@", 1)[0]


def _describe(fp: dict[str, Any]) -> str:
    """The half-sentence the feed card shows: 'pipe-delimited, 42 cols' (§2.1)."""
    if fp["ext"] == "parquet":
        return f"parquet, {fp['ncols']} cols"
    if fp["row_width"]:
        return f"fixed-width, {fp['row_width']} chars/row"
    names = {"\t": "tab", "|": "pipe", ",": "comma", ";": "semicolon"}
    if fp["delimiter"]:
        cols = f", {fp['ncols']} cols" if fp["ncols"] else ""
        return f"{names.get(fp['delimiter'], 'delimited')}-delimited{cols}"
    return "single column"


def add(raw_path: str, recursive: bool = False, user: dict[str, Any] | None = None) -> dict[str, Any]:
    """Register one file, or every file in a folder, in place."""
    target = resolve(raw_path)
    if not target.exists():
        raise PathNotFound(f"{target} does not exist")

    if target.is_file():
        paths = [target]
    elif target.is_dir():
        paths = list(_iter_files(target, recursive))
        if len(paths) > config.SCAN_MAX_FILES:
            raise TooManyFiles(
                f"{target} holds {len(paths)} files, over the {config.SCAN_MAX_FILES} "
                "limit — pick a subfolder, or raise AUTOETL_SCAN_MAX_FILES"
            )
    else:
        raise PathNotFound(f"{target} is neither a file nor a directory")

    added: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for p in paths:
        outcome, payload = _add_one(p, user)
        {"added": added, "duplicate": duplicates, "rejected": rejected}[outcome].append(payload)

    return {
        "source_path": str(target),
        "scanned": len(paths),
        "added": added,
        "duplicates": duplicates,
        "rejected": rejected,
    }


def get(file_id: int) -> dict[str, Any] | None:
    """One inbox row, or None if it is gone.

    Lives here because this is the table intake owns. A job created from the Jobs page
    reads the schema off the row rather than having the client send one — the client
    would only have read it from the same place, and two sources for "which schema
    claims this file" is how they come to disagree.
    """
    with connection.transaction() as conn:
        row = conn.execute("SELECT * FROM inbox_files WHERE id = ?", (file_id,)).fetchone()
        return dict(row) if row else None


def delete(file_id: int, user: dict[str, Any] | None = None) -> None:
    """Forget one inbox file without touching its original path or any schema.

    `source_file_id` is ON DELETE SET NULL, so an input schema drafted from the file
    remains a valid definition. The generated sample is app state, though, and is safe
    to remove once nothing in the inbox points at it.
    """
    sample_path: Path | None = None
    with connection.transaction() as conn:
        row = conn.execute("SELECT * FROM inbox_files WHERE id = ?", (file_id,)).fetchone()
        if row is None:
            raise InboxFileNotFound(f"inbox file {file_id} does not exist")
        row = dict(row)

        if row["sample_path"]:
            candidate = Path(row["sample_path"]).resolve()
            samples_dir = Path(config.SAMPLES_DIR).resolve()
            if candidate.is_relative_to(samples_dir):
                sample_path = candidate

        conn.execute("DELETE FROM inbox_files WHERE id = ?", (file_id,))
        event_service.record(
            conn,
            actor=EventActor.USER if user else EventActor.SYSTEM,
            actor_user_id=user["id"] if user else None,
            verb=EventVerb.DELETED,
            object_type=EventObjectType.FILE,
            object_id=file_id,
            summary=f"{_who(user)} removed {row['original_filename']} from the inbox",
            detail={"original_path": row["path"]},
        )

    if sample_path:
        try:
            sample_path.unlink(missing_ok=True)
        except OSError:
            # The database delete is the important operation. A stale generated sample
            # is harmless and reset-data will clean it up later.
            pass
