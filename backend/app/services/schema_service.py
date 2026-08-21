"""Schema service — CRUD, the commit gate (§3.10), and the versioning rule (§3.8):
look up committed rows on (vendor, master_schema_id, structure_fingerprint);
bump version, archive the previous holder, generate system_name.

Also the matcher (§3.8, §4), which lives here rather than in intake because it is a
question about schemas: intake supplies a filename and a fingerprint and gets back the
one committed schema that claims them, or nothing.

Two rules run through everything below:

*Published schemas are reviewed before changing.* Saving a change to a committed schema
returns it to draft. A later commit publishes the reviewed definition again; archived
input schemas remain read-only.

*Nothing here guesses.* Every parse setting on a drafted input schema comes from the
file's own fingerprint, and the filename pattern is a mechanical generalisation of the
filename. The filename supplies an initial vendor; the output master can be selected
later. Confidence stays NULL because no one has been uncertain yet; the draft agent
fills that in later.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..db import connection, queries
from ..etl import duckdb_util
from ..models.enums import (
    EventActor,
    EventObjectType,
    EventVerb,
    FileFormat,
    InboxFileStatus,
    MatchMethod,
    SchemaStatus,
    Source,
)
from . import event_service, fingerprint


class SchemaError(Exception):
    """Base for everything the routes translate into a status code."""


class NotFound(SchemaError):
    pass


class NotEditable(SchemaError):
    """A committed or archived row. §3.8: corrections are a new version, not an edit."""


class Invalid(SchemaError):
    """The request is well-formed but wrong — an unknown master, a bad regex."""


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _who(user: dict[str, Any] | None) -> str:
    if not user:
        return "system"
    return user.get("display_name") or user["email"].split("@", 1)[0]


def _actor(user: dict[str, Any] | None) -> tuple[EventActor, int | None]:
    return (EventActor.USER, user["id"]) if user else (EventActor.SYSTEM, None)


# ------------------------------------------------------------- master schemas


def create_master(
    name: str,
    description: str | None,
    fields: list[dict[str, Any]],
    user: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A new draft master. Fields arrive as a list and are numbered by position."""
    with connection.transaction() as conn:
        cur = conn.execute(
            "INSERT INTO master_schemas (name, description, status, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name, description, SchemaStatus.DRAFT.value,
             user["id"] if user else None, _iso_now()),
        )
        master_id = int(cur.lastrowid)
        _replace_master_fields(conn, master_id, fields)

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.CREATED,
            object_type=EventObjectType.MASTER_SCHEMA,
            object_id=master_id,
            summary=f"{_who(user)} created master schema {name} ({len(fields)} fields)",
        )
        return _master_row(conn, master_id)


def _replace_master_fields(
    conn: sqlite3.Connection, master_id: int, fields: list[dict[str, Any]]
) -> None:
    """Insert a brand-new master's fields. Only safe on a row nothing references yet —
    every later edit goes through `_sync_master_fields`."""
    conn.execute("DELETE FROM master_fields WHERE master_schema_id = ?", (master_id,))
    for ord_, f in enumerate(fields, start=1):
        conn.execute(
            "INSERT INTO master_fields (master_schema_id, ord, name, description, dtype, "
            "regex, required, example_value) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                master_id,
                ord_,
                f["name"],
                f.get("description"),
                f.get("dtype", "VARCHAR"),
                f.get("regex"),
                1 if f.get("required") else 0,
                f.get("example_value"),
            ),
        )


def _sync_master_fields(
    conn: sqlite3.Connection, master_id: int, fields: list[dict[str, Any]]
) -> dict[str, int]:
    """Apply an edited field list while keeping every surviving field's id.

    Delete-and-reinsert is the obvious implementation and the wrong one: `mappings`
    reference `master_fields.id` under ON DELETE RESTRICT, so a master that any input
    schema maps into could never be edited at all — not even to fix a typo in a regex.
    Matching on id instead means a rename, a retype, and a reorder all leave the
    mappings pointing where they were.

    Removing a field does drop the mappings that targeted it, because there is nothing
    else they could mean. The count comes back so the caller can say so.
    """
    existing = {
        r["id"]: dict(r)
        for r in conn.execute(
            "SELECT * FROM master_fields WHERE master_schema_id = ?", (master_id,)
        )
    }

    # A field id is an identity, not a hint.  Without this check a stale id from a
    # different master would make every local field look removed; the deletion pass
    # below would then drop its mappings before the insert failed or created a new
    # field.  The UI always sends the ids it received, so a mismatch is a stale edit
    # and must be rejected before mutating anything.
    supplied_ids = {f["id"] for f in fields if f.get("id") is not None}
    foreign_ids = supplied_ids - set(existing)
    if foreign_ids:
        rendered = ", ".join(str(field_id) for field_id in sorted(foreign_ids))
        raise Invalid(f"field id(s) {rendered} do not belong to this master schema")

    supplied_id_list = [f["id"] for f in fields if f.get("id") is not None]
    duplicate_ids = sorted({field_id for field_id in supplied_id_list if supplied_id_list.count(field_id) > 1})
    if duplicate_ids:
        rendered = ", ".join(str(field_id) for field_id in duplicate_ids)
        raise Invalid(f"field id(s) may appear only once: {rendered}")

    names = [f["name"] for f in fields]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise Invalid(f"field names must be unique: {', '.join(duplicates)}")

    keep = {f["id"] for f in fields if f.get("id")}

    dropped_mappings = 0
    removed = [fid for fid in existing if fid not in keep]
    for field_id in removed:
        cur = conn.execute("DELETE FROM mappings WHERE master_field_id = ?", (field_id,))
        dropped_mappings += cur.rowcount
        conn.execute("DELETE FROM master_fields WHERE id = ?", (field_id,))

    # UNIQUE(master_schema_id, ord) collides halfway through any reorder, so park every
    # surviving row on a negative ordinal first. Nothing else uses negatives, and the
    # whole sync is inside one transaction.
    conn.execute(
        "UPDATE master_fields SET ord = -ord WHERE master_schema_id = ?", (master_id,)
    )

    added = 0
    for ord_, f in enumerate(fields, start=1):
        values = (
            ord_,
            f["name"],
            f.get("description"),
            f.get("dtype", "VARCHAR"),
            f.get("regex"),
            1 if f.get("required") else 0,
            f.get("example_value"),
        )
        if f.get("id") and f["id"] in existing:
            conn.execute(
                "UPDATE master_fields SET ord = ?, name = ?, description = ?, dtype = ?, "
                "regex = ?, required = ?, example_value = ? "
                "WHERE id = ? AND master_schema_id = ?",
                (*values, f["id"], master_id),
            )
        else:
            conn.execute(
                "INSERT INTO master_fields (master_schema_id, ord, name, description, "
                "dtype, regex, required, example_value) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (master_id, *values),
            )
            added += 1

    return {"added": added, "removed": len(removed), "dropped_mappings": dropped_mappings}


def _master_dependents(conn: sqlite3.Connection, master_id: int) -> list[dict[str, Any]]:
    """Input schemas targeting this master, at any status.

    Editing no longer needs this — `_sync_master_fields` keeps field ids stable, so a
    master in use can be corrected. Deleting the whole master still does:
    `input_schemas.master_schema_id` is ON DELETE RESTRICT, and there is nothing
    sensible for a schema whose target format no longer exists.
    """
    return [
        dict(r)
        for r in conn.execute(
            "SELECT id, system_name, vendor, status FROM input_schemas "
            "WHERE master_schema_id = ? ORDER BY id",
            (master_id,),
        )
    ]


# What a mapping, an export, or a VALIDATE run actually depends on. Everything else on
# a master field is annotation: read by people and by the draft agent, referenced by no
# executing code.
def _is_annotation_only(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> bool:
    """True when the edit changes only descriptions and examples.

    The distinction decides one thing: whether saving un-commits the master. Improving a
    field description on a live master should not take it out of service; changing a
    dtype should.
    """
    if len(existing) != len(incoming):
        return False
    for old, new in zip(existing, incoming):
        # Missing ids mean new fields. They are not annotation edits: syncing them
        # deletes the old rows (and their mappings) before inserting replacements.
        if new.get("id") != old["id"]:
            return False
        if old["name"] != new.get("name"):
            return False
        if old["dtype"] != new.get("dtype", "VARCHAR"):
            return False
        if (old["regex"] or None) != (new.get("regex") or None):
            return False
        if bool(old["required"]) != bool(new.get("required")):
            return False
    return True


def _revert_master_to_draft(
    conn: sqlite3.Connection, row: dict[str, Any], user: dict[str, Any] | None
) -> None:
    """Un-commit (§3.6).

    Input schemas already targeting this master keep working: the matcher keys off
    `input_schemas.status`, not the master's, and their mappings still point at the same
    field ids. What a draft master loses is being *selectable* as a target for new input
    schemas, which is what "not published yet" should mean.
    """
    conn.execute(
        "UPDATE master_schemas SET status = ?, committed_at = NULL, committed_by = NULL "
        "WHERE id = ?",
        (SchemaStatus.DRAFT.value, row["id"]),
    )
    actor, actor_user_id = _actor(user)
    event_service.record(
        conn,
        actor=actor,
        actor_user_id=actor_user_id,
        verb=EventVerb.EDITED,
        object_type=EventObjectType.MASTER_SCHEMA,
        object_id=row["id"],
        summary=f"{_who(user)} reverted master schema {row['name']} to draft",
        detail={"from": SchemaStatus.COMMITTED.value},
    )


def uncommit_master(master_id: int, user: dict[str, Any] | None = None) -> dict[str, Any]:
    """Put a committed master back into draft without editing it.

    §3.6 says corrections go through a new version, but master schemas have no
    versioning — no version column, no archived status, unlike §3.8's input schemas. So
    reverting is the correction path, and this is it done deliberately rather than as a
    side effect of a save.
    """
    with connection.transaction() as conn:
        row = _require_master(conn, master_id)
        if row["status"] == SchemaStatus.DRAFT.value:
            return _master_row(conn, master_id)
        _revert_master_to_draft(conn, row, user)
        return _master_row(conn, master_id)


def update_master(
    master_id: int, patch: dict[str, Any], user: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Save an edit. Every attribute of every field is editable, at any status.

    What used to be refused here — editing a master that input schemas map into — is now
    safe by construction, because `_sync_master_fields` keeps field ids stable. What
    remains is the rule you actually see: a *structural* change to a committed master
    reverts it to draft, since a save is not a publish. Annotation never reverts
    anything, because nothing executing reads a description.
    """
    with connection.transaction() as conn:
        row = _require_master(conn, master_id)
        existing = _master_fields(conn, master_id)
        fields = patch.get("fields")

        structural = patch.get("name") is not None and patch["name"] != row["name"]
        if fields is not None and not _is_annotation_only(existing, fields):
            structural = True

        # The review cycle is uniform: every saved edit to a published master returns
        # it to draft, including descriptions and examples. The caller decides when to
        # publish it again by committing the reviewed draft.
        if patch and row["status"] != SchemaStatus.DRAFT.value:
            _revert_master_to_draft(conn, row, user)

        sets, params = [], []
        # `description: null` is an explicit PATCH request to clear the value.  Using
        # `patch.get(...) is not None` made the master editor appear to save a blank
        # description, only for the old value to return on reload.
        if "name" in patch:
            if patch["name"] is None:
                raise Invalid("name cannot be null")
            sets.append("name = ?")
            params.append(patch["name"])
        if "description" in patch:
            sets.append("description = ?")
            params.append(patch["description"])
        if sets:
            params.append(master_id)
            conn.execute(f"UPDATE master_schemas SET {', '.join(sets)} WHERE id = ?", params)

        changes: dict[str, int] = {}
        if fields is not None:
            changes = _sync_master_fields(conn, master_id, fields)

        if not structural:
            summary = f"{_who(user)} updated descriptions on {row['name']}"
        else:
            summary = f"{_who(user)} edited master schema {row['name']}"
            if changes.get("dropped_mappings"):
                # Never silent: an expression somebody wrote just stopped existing.
                summary += (
                    f" — removed {changes['removed']} field(s), dropping "
                    f"{changes['dropped_mappings']} mapping(s)"
                )

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.EDITED,
            object_type=EventObjectType.MASTER_SCHEMA,
            object_id=master_id,
            summary=summary,
            detail={"structural": structural, **changes},
        )
        return _master_row(conn, master_id)


def commit_master(master_id: int, user: dict[str, Any] | None = None) -> dict[str, Any]:
    """Freeze a master so input schemas may target it.

    The `(status='committed') = (committed_at IS NOT NULL)` invariant §3.6 states is
    enforced by writing all three columns in one statement — there is no path here that
    sets one without the others.
    """
    with connection.transaction() as conn:
        row = _require_master(conn, master_id)
        if row["status"] == SchemaStatus.COMMITTED.value:
            return _master_row(conn, master_id)

        fields = _master_fields(conn, master_id)
        if not fields:
            raise Invalid("a master schema with no fields has nothing to map into")

        try:
            conn.execute(
                "UPDATE master_schemas SET status = ?, committed_at = ?, committed_by = ? "
                "WHERE id = ?",
                (SchemaStatus.COMMITTED.value, _iso_now(),
                 user["id"] if user else None, master_id),
            )
        except sqlite3.IntegrityError as exc:
            # ux_master_name_committed: one committed row per name (§3.6).
            raise Invalid(
                f"a committed master schema named {row['name']!r} already exists"
            ) from exc

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.COMMITTED,
            object_type=EventObjectType.MASTER_SCHEMA,
            object_id=master_id,
            summary=f"{_who(user)} committed master schema {row['name']}",
        )
        return _master_row(conn, master_id)


def delete_master(master_id: int, user: dict[str, Any] | None = None) -> None:
    """Gated by dependents rather than by status, for the same reason reverting is: a
    committed master nothing maps into protects nothing, and making someone revert it
    first would be a step with no decision in it. `master_fields` cascades away with
    the row; `mappings` would not, which is what the check is really preventing."""
    with connection.transaction() as conn:
        row = _require_master(conn, master_id)
        dependents = _master_dependents(conn, master_id)
        if dependents:
            names = ", ".join(d["system_name"] or f"{d['vendor']} (draft)" for d in dependents)
            raise NotEditable(
                f"{len(dependents)} input schema(s) map into {row['name']}: {names}. "
                "Delete or re-target them first."
            )
        conn.execute("DELETE FROM master_schemas WHERE id = ?", (master_id,))

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.DELETED,
            object_type=EventObjectType.MASTER_SCHEMA,
            object_id=master_id,
            summary=f"{_who(user)} deleted master schema {row['name']}",
        )


def get_master(master_id: int) -> dict[str, Any]:
    conn = connection.connect()
    try:
        return _master_row(conn, master_id)
    finally:
        conn.close()


def list_masters(status: str | None = None) -> list[dict[str, Any]]:
    conn = connection.connect()
    try:
        sql = "SELECT * FROM master_schemas"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY id DESC"
        rows = [dict(r) for r in conn.execute(sql, params)]
        for row in rows:
            row["fields"] = _master_fields(conn, row["id"])
            row["dependents"] = len(_master_dependents(conn, row["id"]))
        return rows
    finally:
        conn.close()


def _require_master(conn: sqlite3.Connection, master_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM master_schemas WHERE id = ?", (master_id,)).fetchone()
    if row is None:
        raise NotFound(f"master schema {master_id} does not exist")
    return dict(row)


def _master_fields(conn: sqlite3.Connection, master_id: int) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM master_fields WHERE master_schema_id = ? ORDER BY ord",
            (master_id,),
        )
    ]


def _master_row(conn: sqlite3.Connection, master_id: int) -> dict[str, Any]:
    row = _require_master(conn, master_id)
    row["fields"] = _master_fields(conn, master_id)
    # The UI needs this to know whether ✎ can do anything: a committed master with no
    # dependents is editable (via revert), one with dependents is genuinely frozen.
    row["dependents"] = len(_master_dependents(conn, master_id))
    return row


# -------------------------------------------------------------- input schemas


def suggest_filename_pattern(filename: str) -> str:
    """Generalise one filename into the regex §3.8's matcher tests.

    `acme_claims_0817.csv` → `^acme_claims_\\d+\\.csv$`. Every digit run becomes `\\d+`
    and everything else is escaped literally, because the varying part of a vendor's
    filename is essentially always the date or a sequence number. The extension stays
    literal, which is a second reason a .parquet cannot drift onto a csv schema.

    A suggestion, not a decision — §2.2 gives it a live tester so a human can correct it
    before commit.
    """
    parts = re.split(r"(\d+)", filename)
    body = "".join(r"\d+" if p.isdigit() else re.escape(p) for p in parts if p != "")
    return f"^{body}$"


def create_input_from_file(
    file_id: int,
    vendor: str,
    master_schema_id: int | None,
    user: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Draft an input schema from a fingerprinted file, deterministically.

    This is the half of `POST /schemas/input/draft-from-file` that needs no model: parse
    settings from `fingerprint_json`, the column list from the sample, a mapping stub per
    selected master field, and a suggested filename pattern. An output master is optional
    at this stage; it is required only when the draft is committed.
    """
    with connection.transaction() as conn:
        file_row = conn.execute(
            "SELECT * FROM inbox_files WHERE id = ?", (file_id,)
        ).fetchone()
        if file_row is None:
            raise NotFound(f"inbox file {file_id} does not exist")
        file_row = dict(file_row)
        if not file_row["fingerprint_json"]:
            raise Invalid(
                f"file {file_id} has no fingerprint — it was rejected as unreadable"
            )

        if master_schema_id is not None:
            master = _require_master(conn, master_schema_id)
            if master["status"] != SchemaStatus.COMMITTED.value:
                raise Invalid(
                    f"master schema {master['name']} is a draft; only committed masters "
                    "are selectable as a target (§3.6)"
                )

        fp = json.loads(file_row["fingerprint_json"])
        cur = conn.execute(
            "INSERT INTO input_schemas (vendor, master_schema_id, version, status, "
            "file_format, delimiter, has_header, encoding, row_width, ncols, "
            "structure_fingerprint, filename_pattern, source_file_id, created_by, created_at) "
            "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                vendor,
                master_schema_id,
                SchemaStatus.DRAFT.value,
                fingerprint.file_format(fp),
                fp.get("delimiter"),
                1 if fp.get("has_header") else 0,
                fp.get("encoding") or "utf-8",
                fp.get("row_width"),
                fp.get("ncols"),
                fingerprint.structure_fingerprint(fp),
                suggest_filename_pattern(file_row["original_filename"]),
                file_id,
                user["id"] if user else None,
                _iso_now(),
            ),
        )
        schema_id = int(cur.lastrowid)

        sample = Path(file_row["sample_path"]) if file_row["sample_path"] else None
        for ord_, (name, samples) in enumerate(_columns_from_sample(fp, sample), start=1):
            conn.execute(
                "INSERT INTO input_fields (input_schema_id, ord, name, dtype_guess, "
                "sample_values_json) VALUES (?, ?, ?, 'VARCHAR', ?)",
                (schema_id, ord_, name, json.dumps(samples)),
            )

        # A stub per master field, so the Studio grid and the commit gate both see a
        # complete row set from the start. `source` stays 'agent' until someone edits.
        if master_schema_id is not None:
            for field in _master_fields(conn, master_schema_id):
                conn.execute(
                    "INSERT INTO mappings (input_schema_id, master_field_id, source) "
                    "VALUES (?, ?, ?)",
                    (schema_id, field["id"], Source.AGENT.value),
                )

        # The file is now being worked on by this draft, so it no longer belongs in
        # the unclaimed queue. It is not "matched" yet: only a committed schema is
        # live enough to claim a file for processing.
        conn.execute(
            "UPDATE inbox_files SET status = ?, match_method = ?, match_confidence = NULL, "
            "input_schema_id = ? WHERE id = ?",
            (InboxFileStatus.DRAFTING.value, MatchMethod.HUMAN.value, schema_id, file_id),
        )

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.CREATED,
            object_type=EventObjectType.INPUT_SCHEMA,
            object_id=schema_id,
            summary=(
                f"{_who(user)} drafted an input schema for {vendor} "
                f"from {file_row['original_filename']}"
            ),
            detail={"file_id": file_id, "master_schema_id": master_schema_id},
        )
        return _input_row(conn, schema_id)


def _columns_from_sample(
    fp: dict[str, Any], sample: Path | None
) -> list[tuple[str, list[str]]]:
    """(name, up to three sample values) per source column, read from the ~100-line
    sample rather than the original — §5 grants the agent that path and only that path,
    and this is the same data the agent will reason over.

    Fixed-width files come back empty: their column list *is* the width map, and nothing
    deterministic can infer where one field ends and the next begins. That stays a human
    or agent decision (§3.9).
    """
    if sample is None or not sample.exists():
        return []
    if fp.get("row_width"):
        return []

    import csv as _csv

    # The sample of a parquet is written as CSV (§3.5), so the delimiter that read it
    # is not necessarily the delimiter of the original.
    delimiter = "," if fp.get("ext") == "parquet" else (fp.get("delimiter") or ",")
    lines = sample.read_text(encoding="utf-8", errors="replace").splitlines()
    rows = [r for r in _csv.reader(lines, delimiter=delimiter) if r]
    if not rows:
        return []

    if fp.get("has_header") or fp.get("ext") == "parquet":
        names, body = rows[0], rows[1:]
    else:
        # §3.9: agent-invented names for a headerless file. col_01 keeps them sorting
        # in source order, which `ord` also relies on.
        names = [f"col_{i:02d}" for i in range(1, len(rows[0]) + 1)]
        body = rows

    out: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for i, raw in enumerate(names):
        name = _safe_column_name(raw, i, seen)
        seen.add(name)
        out.append((name, [r[i] for r in body[:3] if i < len(r)]))
    return out


def _safe_column_name(raw: str, index: int, seen: set[str]) -> str:
    """Expressions reference these directly, so they have to be legal identifiers, and
    UNIQUE(input_schema_id, name) means a vendor's two blank headers cannot both be ''."""
    name = re.sub(r"\W+", "_", raw.strip().lower()).strip("_")
    if not name or name[0].isdigit():
        name = f"col_{index + 1:02d}"
    candidate, n = name, 2
    while candidate in seen:
        candidate, n = f"{name}_{n}", n + 1
    return candidate


def update_input(
    schema_id: int, patch: dict[str, Any], user: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Edit an input schema's metadata.

    Like a master schema, saving a change to a committed input moves it back to draft;
    the person editing can then review the whole definition and commit it again.
    Archived rows remain historical records and cannot be changed.
    """
    editable = (
        "vendor", "master_schema_id", "file_format", "delimiter", "quote_char",
        "has_header", "skip_rows", "encoding", "row_width", "ncols",
        "filename_pattern", "precondition_sql", "autonomy_override",
    )
    with connection.transaction() as conn:
        row = _require_input(conn, schema_id)
        has_changes = any(column in patch for column in editable) or "fields" in patch
        if row["status"] == SchemaStatus.ARCHIVED.value:
            raise NotEditable(f"input schema {schema_id} is archived and read-only")
        if has_changes and row["status"] == SchemaStatus.COMMITTED.value:
            _revert_input_to_draft(conn, row, user)

        if patch.get("filename_pattern") is not None:
            _require_valid_regex(patch["filename_pattern"])

        if patch.get("precondition_sql"):
            result = duckdb_util.check_precondition(
                patch["precondition_sql"],
                [f["name"] for f in _input_fields(conn, schema_id)],
                sample_path=_sample_for(conn, row),
            )
            if not result.ok:
                raise Invalid(f"precondition does not compile: {result.error}")

        if patch.get("master_schema_id") is not None:
            master = _require_master(conn, patch["master_schema_id"])
            if patch["master_schema_id"] != row["master_schema_id"]:
                if master["status"] != SchemaStatus.COMMITTED.value:
                    raise Invalid("only committed master schemas are selectable as a target")
                _retarget_mappings(conn, schema_id, patch["master_schema_id"])

        if patch.get("fields") is not None:
            _sync_input_fields(conn, schema_id, patch["fields"])

        sets, params = [], []
        for column in editable:
            if column in patch and patch[column] is not None:
                value = patch[column]
                if column == "has_header":
                    value = 1 if value else 0
                sets.append(f"{column} = ?")
                params.append(value)
        if sets:
            params.append(schema_id)
            conn.execute(f"UPDATE input_schemas SET {', '.join(sets)} WHERE id = ?", params)

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.EDITED,
            object_type=EventObjectType.INPUT_SCHEMA,
            object_id=schema_id,
            summary=f"{_who(user)} edited input schema for {row['vendor']}",
            detail={"changed": sorted(k for k in patch if patch[k] is not None)},
        )
        return _input_row(conn, schema_id)


def _sync_input_fields(
    conn: sqlite3.Connection, schema_id: int, fields: list[dict[str, Any]]
) -> None:
    """Update source-column names and type hints without replacing their identities.

    Mappings are expressions over these names, so any source-column edit invalidates
    their cached syntax verdict. The commit gate then makes the edited expressions be
    checked again before the schema can be published.
    """
    existing = {row["id"]: dict(row) for row in conn.execute(
        "SELECT * FROM input_fields WHERE input_schema_id = ?", (schema_id,)
    )}
    incoming_ids = [field["id"] for field in fields]
    if set(incoming_ids) != set(existing):
        raise Invalid("source columns cannot be added or removed here")
    if len(incoming_ids) != len(set(incoming_ids)):
        raise Invalid("each source column may appear only once")

    names = [field["name"] for field in fields]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise Invalid(f"source column names must be unique: {', '.join(duplicates)}")

    changed = False
    for ord_, field in enumerate(fields, start=1):
        before = existing[field["id"]]
        if (
            before["name"] != field["name"]
            or before["dtype_guess"] != field.get("dtype_guess", "VARCHAR")
            or before["width"] != field.get("width")
            or before["ord"] != ord_
        ):
            changed = True
        conn.execute(
            "UPDATE input_fields SET ord = ?, name = ?, dtype_guess = ?, width = ? "
            "WHERE id = ? AND input_schema_id = ?",
            (ord_, field["name"], field.get("dtype_guess", "VARCHAR"), field.get("width"),
             field["id"], schema_id),
        )

    if changed:
        conn.execute("UPDATE mappings SET syntax_ok = NULL WHERE input_schema_id = ?", (schema_id,))


def _retarget_mappings(conn: sqlite3.Connection, schema_id: int, master_schema_id: int) -> None:
    """Pointing a draft at a different master invalidates every expression: they were
    written to produce a different set of columns. Dropping them is honest; silently
    keeping rows whose master_field_id belongs to another schema is not."""
    conn.execute("DELETE FROM mappings WHERE input_schema_id = ?", (schema_id,))
    for field in _master_fields(conn, master_schema_id):
        conn.execute(
            "INSERT INTO mappings (input_schema_id, master_field_id, source) VALUES (?, ?, ?)",
            (schema_id, field["id"], Source.AGENT.value),
        )


def _revert_input_to_draft(
    conn: sqlite3.Connection, row: dict[str, Any], user: dict[str, Any] | None
) -> None:
    """Make a committed input schema editable again without changing its definition.

    This mirrors masters: changing a published shape is a save followed by an explicit
    commit, not an in-place mutation of the published state. `version` and
    `system_name` are retained while it is a draft; commit recalculates them from the
    schema's then-current lineage.
    """
    conn.execute(
        "UPDATE input_schemas SET status = ?, committed_at = NULL, committed_by = NULL "
        "WHERE id = ?",
        (SchemaStatus.DRAFT.value, row["id"]),
    )
    actor, actor_user_id = _actor(user)
    event_service.record(
        conn,
        actor=actor,
        actor_user_id=actor_user_id,
        verb=EventVerb.EDITED,
        object_type=EventObjectType.INPUT_SCHEMA,
        object_id=row["id"],
        summary=f"{_who(user)} reverted input schema for {row['vendor']} to draft",
        detail={"from": SchemaStatus.COMMITTED.value},
    )


def set_mapping(
    schema_id: int,
    master_field_id: int,
    values: dict[str, Any],
    user: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Upsert one grid cell. The expression is checked through DuckDB on the way in and
    the verdict cached in `syntax_ok` (§3.10), so the gate and the grid never have to
    re-derive it."""
    with connection.transaction() as conn:
        row = _require_input(conn, schema_id)
        if not values:
            raise Invalid("a mapping update needs an expression")
        has_changes = bool(values)
        if row["status"] == SchemaStatus.ARCHIVED.value:
            raise NotEditable(f"input schema {schema_id} is archived and read-only")
        if has_changes and row["status"] == SchemaStatus.COMMITTED.value:
            _revert_input_to_draft(conn, row, user)

        field = conn.execute(
            "SELECT * FROM master_fields WHERE id = ? AND master_schema_id = ?",
            (master_field_id, row["master_schema_id"]),
        ).fetchone()
        if field is None:
            raise Invalid(
                f"master field {master_field_id} does not belong to this schema's target"
            )

        expression = values.get("expression_sql")
        syntax_ok: int | None = None
        if expression:
            result = duckdb_util.check_expression(
                expression,
                [f["name"] for f in _input_fields(conn, schema_id)],
                sample_path=_sample_for(conn, row),
            )
            syntax_ok = 1 if result.ok else 0

        existing = conn.execute(
            "SELECT * FROM mappings WHERE input_schema_id = ? AND master_field_id = ?",
            (schema_id, master_field_id),
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO mappings (input_schema_id, master_field_id, expression_sql, "
                "confidence, source, syntax_ok, last_edited_by, last_edited_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    schema_id, master_field_id, expression, values.get("confidence"),
                    Source.USER.value if user else Source.AGENT.value,
                    syntax_ok, user["id"] if user else None, _iso_now(),
                ),
            )
        else:
            conn.execute(
                "UPDATE mappings SET expression_sql = ?, confidence = ?, source = ?, "
                "syntax_ok = ?, last_edited_by = ?, last_edited_at = ? "
                "WHERE id = ?",
                (
                    expression,
                    values.get("confidence", existing["confidence"]),
                    # §3.10: source flips to 'user' on any human edit, and that is what
                    # makes "🤖 2 self-corrections" countable later.
                    Source.USER.value if user else existing["source"],
                    syntax_ok,
                    user["id"] if user else existing["last_edited_by"],
                    _iso_now(),
                    existing["id"],
                ),
            )

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.EDITED,
            object_type=EventObjectType.MAPPING,
            object_id=schema_id,
            summary=(
                f"{_who(user)} mapped {field['name']} for {row['vendor']}"
                if expression
                else f"{_who(user)} cleared the mapping for {field['name']}"
            ),
            detail={"master_field": field["name"], "expression": expression,
                    "syntax_ok": syntax_ok},
        )
        return _input_row(conn, schema_id)


def commit_gate(schema_id: int) -> list[dict[str, Any]]:
    """Unmapped required fields to show as commit warnings (§3.10)."""
    conn = connection.connect()
    try:
        row = _require_input(conn, schema_id)
        return _blocking(conn, row)
    finally:
        conn.close()


def _blocking(conn: sqlite3.Connection, row: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            queries.COMMIT_GATE_BLOCKING,
            {"input_schema_id": row["id"], "master_schema_id": row["master_schema_id"]},
        )
    ]


def commit_input(schema_id: int, user: dict[str, Any] | None = None) -> dict[str, Any]:
    """Commit warnings, then the versioning rule, then `system_name` — in that order, in one
    transaction (§3.8, §3.10).

    A committed schema is what the matcher matches against and what a job reads its
    configuration from, so everything that makes it trustworthy has to happen before it
    becomes visible in that role.
    """
    with connection.transaction() as conn:
        row = _require_input(conn, schema_id)
        if row["status"] == SchemaStatus.COMMITTED.value:
            return _input_row(conn, schema_id)
        if row["status"] == SchemaStatus.ARCHIVED.value:
            raise NotEditable("an archived schema cannot be re-committed")
        if row["master_schema_id"] is None:
            raise Invalid("select an output master schema before committing")
        if not row["filename_pattern"]:
            raise Invalid("a schema with no filename_pattern can never match a file")

        warnings = _blocking(conn, row)

        peak = conn.execute(
            queries.VERSION_PEAK,
            (row["vendor"], row["master_schema_id"], row["structure_fingerprint"]),
        ).fetchone()["peak"]
        version = (peak + 1) if peak is not None else 1

        conn.execute(
            queries.ARCHIVE_PREVIOUS,
            (row["vendor"], row["master_schema_id"], row["structure_fingerprint"], schema_id),
        )

        master = _require_master(conn, row["master_schema_id"])
        system_name = _system_name(row, master["name"], version)
        try:
            conn.execute(
                "UPDATE input_schemas SET status = ?, version = ?, system_name = ?, "
                "committed_at = ?, committed_by = ? WHERE id = ?",
                (SchemaStatus.COMMITTED.value, version, system_name, _iso_now(),
                 user["id"] if user else None, schema_id),
            )
        except sqlite3.IntegrityError as exc:
            # The 4-column UNIQUE (§3.8): a concurrent commit already took this version.
            raise Invalid(
                "another commit of this lineage won the race — reload and try again"
            ) from exc

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.COMMITTED,
            object_type=EventObjectType.INPUT_SCHEMA,
            object_id=schema_id,
            summary=f"{_who(user)} committed {system_name}",
            detail={"version": version, "system_name": system_name, "warnings": warnings},
        )
        rematch_unclaimed(conn)
        return _input_row(conn, schema_id)


_SHAPE_TOKENS = {",": "", "\t": "tab", "|": "pipe", ";": "semi"}


def _shape_token(row: dict[str, Any]) -> str:
    """The part of the name that says *how* the file is read.

    Without it two feeds that differ only in separator both want `acme_claims_4_v1`,
    and `system_name` is UNIQUE — so the second one could not be committed at all. The
    column count alone stopped being enough the moment the delimiter became part of the
    structure, because changing the separator never changes how many columns there are.

    Fixed-width needs nothing: its size component is already the row width, not a
    column count, so it cannot collide with a delimited schema of the same vendor.
    """
    if row["file_format"] == FileFormat.PARQUET.value:
        return "parquet"
    if row["file_format"] == FileFormat.FIXED.value:
        return ""
    return _SHAPE_TOKENS.get(row["delimiter"] or ",", "delim")


def _system_name(row: dict[str, Any], master_name: str, version: int) -> str:
    """`<vendor>_<master>_<ncols|width>[_<shape>]_v<n>` — §3.8's example is
    `acme_claims_42_v3` for a master called `claims_master`, so the redundant suffix
    comes off, and a comma feed carries no shape token so that example still holds."""
    master = re.sub(r"_master$", "", master_name)
    size = row["ncols"] if row["ncols"] is not None else row["row_width"]
    parts = [row["vendor"], master, str(size if size is not None else 0)]
    shape = _shape_token(row)
    if shape:
        parts.append(shape)
    parts.append(f"v{version}")
    return "_".join(parts)


def get_input(schema_id: int) -> dict[str, Any]:
    conn = connection.connect()
    try:
        return _input_row(conn, schema_id)
    finally:
        conn.close()


def list_inputs(status: str | None = None, vendor: str | None = None) -> list[dict[str, Any]]:
    conn = connection.connect()
    try:
        sql, params = "SELECT * FROM input_schemas", []
        where = []
        if status:
            where.append("status = ?")
            params.append(status)
        if vendor:
            where.append("vendor = ?")
            params.append(vendor)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC"
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def delete_input(schema_id: int, user: dict[str, Any] | None = None) -> None:
    with connection.transaction() as conn:
        row = _require_input(conn, schema_id)
        if row["status"] != SchemaStatus.DRAFT.value:
            raise NotEditable(f"a {row['status']} input schema cannot be deleted")
        # Undo the temporary claim created with this draft. A deleted draft should put
        # its file back in the queue rather than leaving it stuck as "drafting".
        conn.execute(
            "UPDATE inbox_files SET status = ?, match_method = ?, match_confidence = NULL, "
            "input_schema_id = NULL WHERE input_schema_id = ? AND status = ?",
            (InboxFileStatus.FINGERPRINTED.value, MatchMethod.NONE.value,
             schema_id, InboxFileStatus.DRAFTING.value),
        )
        conn.execute("DELETE FROM input_schemas WHERE id = ?", (schema_id,))

        actor, actor_user_id = _actor(user)
        event_service.record(
            conn,
            actor=actor,
            actor_user_id=actor_user_id,
            verb=EventVerb.DELETED,
            object_type=EventObjectType.INPUT_SCHEMA,
            object_id=schema_id,
            summary=f"{_who(user)} deleted the draft input schema for {row['vendor']}",
        )


def _require_input(conn: sqlite3.Connection, schema_id: int) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM input_schemas WHERE id = ?", (schema_id,)).fetchone()
    if row is None:
        raise NotFound(f"input schema {schema_id} does not exist")
    return dict(row)


def _input_fields(conn: sqlite3.Connection, schema_id: int) -> list[dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM input_fields WHERE input_schema_id = ? ORDER BY ord", (schema_id,)
        )
    ]


def _input_row(conn: sqlite3.Connection, schema_id: int) -> dict[str, Any]:
    row = _require_input(conn, schema_id)
    row["master_schema_name"] = (
        _require_master(conn, row["master_schema_id"])["name"]
        if row["master_schema_id"] is not None
        else None
    )
    row["fields"] = _input_fields(conn, schema_id)
    row["mappings"] = [] if row["master_schema_id"] is None else [
        dict(r)
        for r in conn.execute(
            queries.MAPPINGS_FOR_SCHEMA,
            {"input_schema_id": schema_id, "master_schema_id": row["master_schema_id"]},
        )
    ]
    return row


def _sample_for(conn: sqlite3.Connection, row: dict[str, Any]) -> Path | None:
    """The sample of the file this schema was drafted from — what turns a syntax check
    into a row-1 preview."""
    if not row.get("source_file_id"):
        return None
    file_row = conn.execute(
        "SELECT sample_path FROM inbox_files WHERE id = ?", (row["source_file_id"],)
    ).fetchone()
    if file_row is None or not file_row["sample_path"]:
        return None
    path = Path(file_row["sample_path"])
    return path if path.exists() else None


def _require_valid_regex(pattern: str) -> None:
    try:
        re.compile(pattern)
    except re.error as exc:
        raise Invalid(f"filename_pattern is not a valid regex: {exc}") from exc


def check(schema_id: int, expression: str, kind: str = "mapping") -> duckdb_util.CheckResult:
    """`POST /mappings/check` — the same DuckDB call `set_mapping` makes, without
    storing anything. The Studio calls it on every keystroke pause."""
    conn = connection.connect()
    try:
        row = _require_input(conn, schema_id)
        columns = [f["name"] for f in _input_fields(conn, schema_id)]
        sample = _sample_for(conn, row)
    finally:
        conn.close()

    if kind == "precondition":
        return duckdb_util.check_precondition(expression, columns, sample_path=sample)
    return duckdb_util.check_expression(expression, columns, sample_path=sample)


# ------------------------------------------------------------------- matching


def find_match(
    conn: sqlite3.Connection, filename: str, fp: dict[str, Any]
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The three-factor match (§3.8): filename pattern, structure, and format must all
    agree. Returns (the one match, every candidate that agreed).

    Returning both is what lets the caller tell the two non-matches apart. Zero
    candidates means nobody claims this file; two means two committed schemas claim it
    equally, and picking one arbitrarily would be worse than admitting the ambiguity —
    both go to triage.

    A file whose structure_fingerprint is NULL — headerless delimited text — can never
    match. That is deliberate: filename alone is not evidence, and §4 requires every
    factor to agree.
    """
    structure = fingerprint.structure_fingerprint(fp)
    if structure is None:
        return None, []
    file_format = fingerprint.file_format(fp)

    agreed: list[dict[str, Any]] = []
    for row in conn.execute(queries.MATCH_CANDIDATES):
        candidate = dict(row)
        if candidate["structure_fingerprint"] != structure:
            continue
        if candidate["file_format"] != file_format:
            continue
        try:
            if re.fullmatch(candidate["filename_pattern"], filename) is None:
                continue
        except re.error:
            # A committed schema with a broken pattern matches nothing rather than
            # taking the whole scan down with it.
            continue
        agreed.append(candidate)

    return (agreed[0] if len(agreed) == 1 else None), agreed


def rematch_unclaimed(conn: sqlite3.Connection) -> int:
    """Give every unclaimed file another look. Returns how many were claimed.

    Called on commit, because a schema's first act should be to claim the files that
    were waiting for it — including the very file it was drafted from, which was
    fingerprinted before the schema existed and would otherwise sit in the "waiting for
    a schema" queue forever, next to the schema built from it.

    `fingerprinted` rows have no schema yet; `drafting` rows have a human-created draft
    and become matched when that draft is committed. A `matched` file already has an
    answer, and re-deciding it would silently move work between schemas underneath a
    job.
    """
    claimed = 0
    rows = conn.execute(
        "SELECT * FROM inbox_files WHERE status IN (?, ?) AND fingerprint_json IS NOT NULL",
        (InboxFileStatus.FINGERPRINTED.value, InboxFileStatus.DRAFTING.value),
    ).fetchall()

    for row in rows:
        fp = json.loads(row["fingerprint_json"])
        schema, candidates = find_match(conn, row["original_filename"], fp)
        if schema is None:
            continue
        record_match(conn, row["id"], schema, candidates)
        event_service.record(
            conn,
            actor=EventActor.SYSTEM,
            verb=EventVerb.MATCHED,
            object_type=EventObjectType.FILE,
            object_id=row["id"],
            summary=f"{row['original_filename']} matched {schema['system_name']}",
            detail={"input_schema_id": schema["id"], "match_method": "pattern+structure",
                    "trigger": "schema committed"},
        )
        claimed += 1
    return claimed


def record_match(
    conn: sqlite3.Connection,
    file_id: int,
    schema: dict[str, Any] | None,
    candidates: list[dict[str, Any]],
) -> tuple[str, str]:
    """Write the match outcome onto the inbox row. Returns (status, match_method) so the
    caller can phrase its own event.

    An unmatched file stays at `fingerprinted` with `match_method='none'` rather than
    moving to `drafting`: until the draft agent exists there is nothing to advance it,
    and a card that spins forever is a worse lie than one that says nobody claimed it.
    """
    if schema is not None:
        conn.execute(
            "UPDATE inbox_files SET status = ?, match_method = ?, match_confidence = NULL, "
            "input_schema_id = ? WHERE id = ?",
            (InboxFileStatus.MATCHED.value, MatchMethod.PATTERN_STRUCTURE.value,
             schema["id"], file_id),
        )
        return InboxFileStatus.MATCHED.value, MatchMethod.PATTERN_STRUCTURE.value

    conn.execute(
        "UPDATE inbox_files SET match_method = ?, match_confidence = NULL WHERE id = ?",
        (MatchMethod.NONE.value, file_id),
    )
    return InboxFileStatus.FINGERPRINTED.value, MatchMethod.NONE.value
