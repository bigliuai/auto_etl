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
from pathlib import Path
from typing import Any

from ..core import clock, config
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
from . import autonomy, event_service, fingerprint


class SchemaError(Exception):
    """Base for everything the routes translate into a status code."""


class NotFound(SchemaError):
    pass


class NotEditable(SchemaError):
    """A committed or archived row. §3.8: corrections are a new version, not an edit."""


class Invalid(SchemaError):
    """The request is well-formed but wrong — an unknown master, a bad regex."""


def _duplicates(values: list[Any]) -> list[Any]:
    """The values that appear more than once, sorted. Written out three times before
    this — twice for names and once for ids — each with its own quadratic `count()`
    inside a set comprehension."""
    seen: set[Any] = set()
    repeated: set[Any] = set()
    for value in values:
        (repeated if value in seen else seen).add(value)
    return sorted(repeated)


def _set_file_claim(
    conn: sqlite3.Connection,
    file_id: int,
    status: InboxFileStatus,
    method: MatchMethod,
    schema_id: int | None,
) -> None:
    """Record which schema owns a file, and how that was decided.

    The four columns move together or not at all: a `matched` row with no
    `input_schema_id`, or a schema id with `match_method='none'`, is a state nothing
    downstream knows how to read. They were written as four separate UPDATE statements
    in four places, which is four chances to move three of them.

    `match_confidence` is always cleared. Every path through here is deterministic —
    a pattern matched, or a person said so — and §3.5 reserves the column for the
    agent's own guesses.
    """
    conn.execute(
        "UPDATE inbox_files SET status = ?, match_method = ?, match_confidence = NULL, "
        "input_schema_id = ? WHERE id = ?",
        (status.value, method.value, schema_id, file_id),
    )


def _stub_mappings(
    conn: sqlite3.Connection, schema_id: int, master_schema_id: int
) -> None:
    """One empty mapping row per target field, so the Studio grid and the commit gate
    both see a complete row set from the start. `source` stays 'agent' until a person
    edits it, which is what makes the authorship count meaningful later."""
    for field in _master_fields(conn, master_schema_id):
        conn.execute(
            "INSERT INTO mappings (input_schema_id, master_field_id, source) "
            "VALUES (?, ?, ?)",
            (schema_id, field["id"], Source.AGENT.value),
        )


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
             user["id"] if user else None, clock.iso_now()),
        )
        master_id = int(cur.lastrowid)
        _replace_master_fields(conn, master_id, fields)

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.CREATED,
            object_type=EventObjectType.MASTER_SCHEMA,
            object_id=master_id,
            summary=f"{event_service.actor_name(user)} created master schema {name} ({len(fields)} fields)",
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

    duplicate_ids = _duplicates([f["id"] for f in fields if f.get("id") is not None])
    if duplicate_ids:
        rendered = ", ".join(str(field_id) for field_id in duplicate_ids)
        raise Invalid(f"field id(s) may appear only once: {rendered}")

    duplicates = _duplicates([f["name"] for f in fields])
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
    event_service.record(
        conn,
        user=user,
        verb=EventVerb.EDITED,
        object_type=EventObjectType.MASTER_SCHEMA,
        object_id=row["id"],
        summary=f"{event_service.actor_name(user)} reverted master schema {row['name']} to draft",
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
            summary = f"{event_service.actor_name(user)} updated descriptions on {row['name']}"
        else:
            summary = f"{event_service.actor_name(user)} edited master schema {row['name']}"
            if changes.get("dropped_mappings"):
                # Never silent: an expression somebody wrote just stopped existing.
                summary += (
                    f" — removed {changes['removed']} field(s), dropping "
                    f"{changes['dropped_mappings']} mapping(s)"
                )

        event_service.record(
            conn,
            user=user,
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
                (SchemaStatus.COMMITTED.value, clock.iso_now(),
                 user["id"] if user else None, master_id),
            )
        except sqlite3.IntegrityError as exc:
            # ux_master_name_committed: one committed row per name (§3.6).
            raise Invalid(
                f"a committed master schema named {row['name']!r} already exists"
            ) from exc

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.COMMITTED,
            object_type=EventObjectType.MASTER_SCHEMA,
            object_id=master_id,
            summary=f"{event_service.actor_name(user)} committed master schema {row['name']}",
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

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.DELETED,
            object_type=EventObjectType.MASTER_SCHEMA,
            object_id=master_id,
            summary=f"{event_service.actor_name(user)} deleted master schema {row['name']}",
        )


def get_master(master_id: int) -> dict[str, Any]:
    with connection.read() as conn:
        return _master_row(conn, master_id)


def list_masters(status: str | None = None) -> list[dict[str, Any]]:
    with connection.read() as conn:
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


def filename_patterns(row: dict[str, Any]) -> list[str]:
    """The naming rules a schema claims files by. Always a list, possibly empty.

    §3.0 keeps JSON columns as objects rather than bare arrays, so the stored shape is
    `{"patterns": [...]}` and this is the one place that knows it."""
    raw = row.get("filename_patterns_json")
    if not raw:
        return []
    try:
        return list(json.loads(raw).get("patterns") or [])
    except (ValueError, AttributeError):
        # A hand-edited row should not take the matcher down with it: a schema whose
        # patterns cannot be read claims nothing, which is the safe direction.
        return []


def _dump_patterns(patterns: list[str]) -> str:
    """Always a JSON object, even for an empty list. A PATCH only writes columns whose
    value is not None, so returning NULL here would make "remove every pattern"
    unexpressible — and that is a real edit: it is how a schema is taken out of the
    matcher's reach without deleting it."""
    return json.dumps({"patterns": patterns})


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
    *,
    filename_patterns: list[str] | None = None,
    field_names: list[str] | None = None,
    match_method: MatchMethod = MatchMethod.HUMAN,
) -> dict[str, Any]:
    """Draft an input schema from a fingerprinted file, deterministically.

    This is the half of `POST /schemas/input/draft-from-file` that needs no model: parse
    settings from `fingerprint_json`, the column list from the sample, a mapping stub per
    selected master field, and a suggested filename pattern. An output master is optional
    at this stage; it is required only when the draft is committed.

    The three keyword args exist for `commit_identify_proposal`, not for the plain
    deterministic path: `filename_patterns` overrides the auto-suggested one with what
    `identify` verified via `test_filename_pattern`; `field_names` overrides a
    headerless file's `col_01`-style names with what the agent read off the sample
    values; `match_method` records that a classification came from `identify`, not a
    person, for the same reason `attach_file` records `human` rather than leaving the
    column to default.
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
        patterns = filename_patterns or [suggest_filename_pattern(file_row["original_filename"])]
        cur = conn.execute(
            "INSERT INTO input_schemas (vendor, master_schema_id, version, status, "
            "file_format, delimiter, has_header, encoding, row_width, ncols, "
            "structure_fingerprint, filename_patterns_json, source_file_id, created_by, created_at) "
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
                _dump_patterns(patterns),
                file_id,
                user["id"] if user else None,
                clock.iso_now(),
            ),
        )
        schema_id = int(cur.lastrowid)

        sample = Path(file_row["sample_path"]) if file_row["sample_path"] else None
        columns = _columns_from_sample(fp, sample)
        if field_names and len(field_names) == len(columns):
            columns = [(name, samples) for name, (_, samples) in zip(field_names, columns)]
        for ord_, (name, samples) in enumerate(columns, start=1):
            conn.execute(
                "INSERT INTO input_fields (input_schema_id, ord, name, dtype_guess, "
                "sample_values_json) VALUES (?, ?, ?, 'VARCHAR', ?)",
                (schema_id, ord_, name, json.dumps(samples)),
            )

        if master_schema_id is not None:
            _stub_mappings(conn, schema_id, master_schema_id)

        # The file is now being worked on by this draft, so it no longer belongs in
        # the unclaimed queue. It is not "matched" yet: only a committed schema is
        # live enough to claim a file for processing.
        _set_file_claim(
            conn, file_id, InboxFileStatus.DRAFTING, match_method, schema_id
        )

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.CREATED,
            object_type=EventObjectType.INPUT_SCHEMA,
            object_id=schema_id,
            summary=(
                f"{event_service.actor_name(user)} drafted an input schema for {vendor} "
                f"from {file_row['original_filename']}"
            ),
            detail={"file_id": file_id, "master_schema_id": master_schema_id},
        )
        return _input_row(conn, schema_id)


def commit_identify_proposal(proposal: dict[str, Any], user: dict[str, Any] | None = None) -> dict[str, Any]:
    """Turn a reviewed `identify` proposal into a real draft input schema (design
    §4.3): the deterministic path plus the one thing it cannot know — which input
    columns the agent claims for which master field.

    `create_input_from_file` does everything else identically; this only adds
    `source_fields_json` per §9, from `proposal["alignment"]`, so a later mapping
    expression can be checked against what was actually claimed rather than trusted
    on its own say-so. The proposal file itself is removed on success — a proposal
    that has become a real schema has nothing left to say that the schema does not.
    """
    row = create_input_from_file(
        proposal["file_id"],
        proposal["vendor"],
        proposal["master_schema_id"],
        user=user,
        filename_patterns=proposal["filename_patterns"],
        field_names=proposal.get("field_names"),
        match_method=MatchMethod.AGENT,
    )
    schema_id = row["id"]

    with connection.transaction() as conn:
        fields_by_name = {f["name"]: f for f in _master_fields(conn, proposal["master_schema_id"])}
        for align in proposal["alignment"]:
            field = fields_by_name.get(align["master_field"])
            if field is None or not align["source_fields"]:
                continue
            conn.execute(
                "UPDATE mappings SET source_fields_json = ? "
                "WHERE input_schema_id = ? AND master_field_id = ?",
                (json.dumps({"fields": align["source_fields"]}), schema_id, field["id"]),
            )

    proposal_path = config.PROPOSALS_DIR / "identify" / f"file-{proposal['file_id']}.json"
    proposal_path.unlink(missing_ok=True)

    return get_input(schema_id)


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
        "filename_patterns_json", "precondition_sql", "autonomy_override",
    )
    # Changing any of these changes how a file is *read*, so a committed schema goes
    # back to draft for review. Two are deliberately not among them, because neither
    # touches the reading:
    #
    #   filename_patterns_json — it changes only which files the schema claims, and
    #   sending the schema to draft would un-claim every file it already handles, the
    #   opposite of what adding a name asks for. Same reasoning as attach_file.
    #
    #   autonomy_override — it is policy, not content (§2.4). De-committing a live feed
    #   because someone moved its dial would stop the feed, and the person moving the
    #   dial is deciding how much the agent may do to a schema they have already
    #   reviewed, not proposing a new version of it.
    unreviewed = ("filename_patterns_json", "autonomy_override")
    structural = tuple(c for c in editable if c not in unreviewed)
    with connection.transaction() as conn:
        row = _require_input(conn, schema_id)

        # `filename_patterns` is the caller's vocabulary; the column is the storage.
        # Translated before `has_changes` so the exception above is about the column,
        # not about which spelling the caller happened to use.
        if patch.get("filename_patterns") is not None:
            for pattern in patch["filename_patterns"]:
                _require_valid_regex(pattern)
            patterns = list(dict.fromkeys(p for p in patch.pop("filename_patterns") if p.strip()))
            # Commit refuses a schema with no pattern because it could never match a
            # file; leaving that unchecked here would let an edit walk a committed
            # schema into exactly that state, where it stays live, claims nothing, and
            # says nothing about why.
            if not patterns and row["status"] == SchemaStatus.COMMITTED.value:
                raise Invalid(
                    "a committed schema needs at least one filename pattern — "
                    "it would claim no file at all"
                )
            patch["filename_patterns_json"] = _dump_patterns(patterns)

        def _moves(column: str) -> bool:
            """Whether this patch actually changes the column, rather than merely
            mentioning it.

            The Studio PATCHes its whole metadata form on every save, so a pattern-only
            edit arrives carrying every other field at its current value. Testing for
            presence sent a committed schema back to draft for an edit that changed
            nothing about how the file is read — and the person then had to re-commit to
            undo a revert nobody asked for.

            A null never counts, matching the UPDATE below: it skips nulls rather than
            writing them, so a field the caller left empty is not a change either.
            """
            if column not in patch or patch[column] is None:
                return False
            if column == "has_header":
                return bool(patch[column]) != bool(row[column])
            return patch[column] != row[column]

        has_changes = any(_moves(column) for column in structural) or "fields" in patch
        if row["status"] == SchemaStatus.ARCHIVED.value:
            raise NotEditable(f"input schema {schema_id} is archived and read-only")
        if has_changes and row["status"] == SchemaStatus.COMMITTED.value:
            _revert_input_to_draft(conn, row, user)

        if patch.get("precondition_sql"):
            result = duckdb_util.check_precondition(
                patch["precondition_sql"],
                _read_as(conn, row),
                sample_path=_sample_for(conn, row),
            )
            if not result.ok:
                raise Invalid(f"precondition does not compile: {result.error}")

        # §3.8 stores this as one free-text token, and until now only the reader knew
        # its grammar — which meant a typo was accepted here, ignored there, and read
        # back in the Studio as the policy it never became.
        if patch.get("autonomy_override"):
            try:
                autonomy.parse_override(patch["autonomy_override"])
            except ValueError as exc:
                raise Invalid(str(exc)) from exc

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

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.EDITED,
            object_type=EventObjectType.INPUT_SCHEMA,
            object_id=schema_id,
            summary=f"{event_service.actor_name(user)} edited input schema for {row['vendor']}",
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

    duplicates = _duplicates([field["name"] for field in fields])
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
    _stub_mappings(conn, schema_id, master_schema_id)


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
    event_service.record(
        conn,
        user=user,
        verb=EventVerb.EDITED,
        object_type=EventObjectType.INPUT_SCHEMA,
        object_id=row["id"],
        summary=f"{event_service.actor_name(user)} reverted input schema for {row['vendor']} to draft",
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
                _read_as(conn, row),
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
                    syntax_ok, user["id"] if user else None, clock.iso_now(),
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
                    clock.iso_now(),
                    existing["id"],
                ),
            )

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.EDITED,
            object_type=EventObjectType.MAPPING,
            object_id=schema_id,
            summary=(
                f"{event_service.actor_name(user)} mapped {field['name']} for {row['vendor']}"
                if expression
                else f"{event_service.actor_name(user)} cleared the mapping for {field['name']}"
            ),
            detail={"master_field": field["name"], "expression": expression,
                    "syntax_ok": syntax_ok},
        )
        return _input_row(conn, schema_id)


def commit_gate(schema_id: int) -> list[dict[str, Any]]:
    """Unmapped required fields to show as commit warnings (§3.10)."""
    with connection.read() as conn:
        row = _require_input(conn, schema_id)
        return _blocking(conn, row)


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
        if not filename_patterns(row):
            raise Invalid("a schema with no filename pattern can never match a file")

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
                (SchemaStatus.COMMITTED.value, version, system_name, clock.iso_now(),
                 user["id"] if user else None, schema_id),
            )
        except sqlite3.IntegrityError as exc:
            # Two different UNIQUEs can fire here and they mean opposite things: the
            # lineage index is a race with another commit, while system_name is two
            # schemas that genuinely want one identity. Telling the second one it lost
            # a race sends the reader looking for a concurrent user who does not exist.
            if "system_name" in str(exc):
                raise Invalid(
                    f"{system_name} already exists — another schema of this vendor and "
                    "output master reads the same shape. Give one of them a distinct "
                    "vendor name."
                ) from exc
            raise Invalid(
                "another commit of this lineage won the race — reload and try again"
            ) from exc

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.COMMITTED,
            object_type=EventObjectType.INPUT_SCHEMA,
            object_id=schema_id,
            summary=f"{event_service.actor_name(user)} committed {system_name}",
            detail={"version": version, "system_name": system_name, "warnings": warnings},
        )
        rematch_unclaimed(conn)
        return _input_row(conn, schema_id)


#: How a feed is read, as one word for the schema's name. Comma is empty because it is
#: the default every vendor starts from, and §3.8's own example — `acme_claims_42_v3` —
#: is a comma feed: spelling it out would rename every schema that already exists.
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
    with connection.read() as conn:
        return _input_row(conn, schema_id)


def list_inputs(status: str | None = None, vendor: str | None = None) -> list[dict[str, Any]]:
    with connection.read() as conn:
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
        rows = [dict(r) for r in conn.execute(sql, params)]
        for row in rows:
            row["filename_patterns"] = filename_patterns(row)
        return rows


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

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.DELETED,
            object_type=EventObjectType.INPUT_SCHEMA,
            object_id=schema_id,
            summary=f"{event_service.actor_name(user)} deleted the draft input schema for {row['vendor']}",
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


def _projected_version(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    """The version this schema will carry once it is committed.

    A draft holds `version`'s DEFAULT 1 until commit assigns the real number (§3.8).
    That is honest in the database — a draft has no version identity yet — but it made
    the Studio's name preview claim `acme_claims_4_v1` right up to the moment commit
    renamed it `..._v2`. This runs the same VERSION_PEAK lookup commit runs, over the
    same lineage tuple, so the preview and the outcome cannot disagree.

    Committed and archived rows already own their number and are returned unchanged.
    So is a draft with no output master: the lineage is incomplete, and the Studio
    withholds the whole name until one is chosen.
    """
    if row["status"] != SchemaStatus.DRAFT.value or row["master_schema_id"] is None:
        return row["version"]
    peak = conn.execute(
        queries.VERSION_PEAK,
        (row["vendor"], row["master_schema_id"], row["structure_fingerprint"]),
    ).fetchone()["peak"]
    return (peak + 1) if peak is not None else 1


def _input_row(conn: sqlite3.Connection, schema_id: int) -> dict[str, Any]:
    row = _require_input(conn, schema_id)
    row["projected_version"] = _projected_version(conn, row)
    # The API speaks a list; the column stores an object. `filename_patterns` is the
    # only decoder, so the two can never drift apart.
    row["filename_patterns"] = filename_patterns(row)
    row["master_schema_name"] = (
        _require_master(conn, row["master_schema_id"])["name"]
        if row["master_schema_id"] is not None
        else None
    )
    # The name commit will assign, composed by the same function commit calls. The
    # Studio used to build its own preview from vendor/master/size and reached a
    # different answer, because it had no copy of the shape token: a pipe feed
    # previewed as `acme_claims_4_v1` and committed as `acme_claims_4_pipe_v1`. There
    # is one composer now, and it is this one.
    row["projected_system_name"] = (
        _system_name(row, row["master_schema_name"], row["projected_version"])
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


def _read_as(conn: sqlite3.Connection, row: dict[str, Any]) -> dict[str, Any]:
    """The schema in the shape the ETL reads a file with: parse settings plus the
    source columns, the same bundle `job_service.run_context` hands the engine. The
    expression checker takes it whole rather than a list of column names, so the
    preview in the Studio and the import in the job cannot read one file two ways."""
    return {**row, "fields": _input_fields(conn, row["id"])}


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
        raise Invalid(f"filename pattern is not a valid regex: {exc}") from exc


def check(schema_id: int, expression: str, kind: str = "mapping") -> duckdb_util.CheckResult:
    """`POST /mappings/check` — the same DuckDB call `set_mapping` makes, without
    storing anything. The Studio calls it on every keystroke pause."""
    with connection.read() as conn:
        row = _require_input(conn, schema_id)
        schema = _read_as(conn, row)
        sample = _sample_for(conn, row)

    if kind == "precondition":
        return duckdb_util.check_precondition(expression, schema, sample_path=sample)
    return duckdb_util.check_expression(expression, schema, sample_path=sample)


def preview(
    schema_id: int, expression: str, master_field_id: int, rows: int = 20
) -> dict[str, Any]:
    """`preview_expression` (agent tool, design §5.2) — the same schema+sample bundle
    `check` assembles, plus the one master field's regex to verdict against."""
    with connection.read() as conn:
        row = _require_input(conn, schema_id)
        schema = _read_as(conn, row)
        sample = _sample_for(conn, row)
        field_row = conn.execute(
            "SELECT * FROM master_fields WHERE id = ?", (master_field_id,)
        ).fetchone()
        if field_row is None:
            raise NotFound(f"master field {master_field_id} does not exist")
        field = dict(field_row)

    return duckdb_util.preview_expression(
        expression, schema, field, sample_path=sample, rows=rows
    )


# ------------------------------------------------------------------- matching


def _any_pattern_matches(row: dict[str, Any], filename: str) -> bool:
    """Does any of a schema's naming rules claim this filename?

    Any-of, not all-of: the patterns are alternatives, because one feed outlives one
    naming convention. A committed schema carrying a pattern that no longer compiles
    skips that pattern rather than taking the whole scan down — the other patterns, and
    every other schema, still get their answer.
    """
    for pattern in filename_patterns(row):
        try:
            if re.fullmatch(pattern, filename) is not None:
                return True
        except re.error:
            continue
    return False


def attach_file(
    file_id: int,
    schema_id: int,
    add_pattern: str | None = None,
    user: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Claim a file for a committed schema by hand, and optionally teach the schema the
    naming rule that would have claimed it (§3.5's `match_method='human'`).

    This exists because the three factors are not equally reliable. Structure and format
    are read from the bytes; the filename pattern is a guess generalised from whichever
    file the schema was drafted from, and a vendor renaming `acme_claims_0818.csv` to
    `acme_claims_2026-08-21.csv` breaks it while changing nothing about the data. The
    file still has to *fit* — same structure, same format — so this resolves a naming
    mismatch and never overrides the evidence.

    Adding a pattern does not send the schema back to draft, unlike every other edit
    (§3.8). Nothing about how the file is read changes, and reverting would un-claim the
    files the schema already handles — the opposite of what attaching one more asks for.
    """
    with connection.transaction() as conn:
        file_row = conn.execute(
            "SELECT * FROM inbox_files WHERE id = ?", (file_id,)
        ).fetchone()
        if file_row is None:
            raise NotFound(f"file {file_id} not found")
        file_row = dict(file_row)
        if file_row["input_schema_id"] is not None:
            raise Invalid(
                f"{file_row['original_filename']} is already matched to a schema"
            )
        if not file_row["fingerprint_json"]:
            raise Invalid(f"{file_row['original_filename']} has no fingerprint to check")

        row = _require_input(conn, schema_id)
        if row["status"] != SchemaStatus.COMMITTED.value:
            raise NotEditable(
                f"{row['system_name'] or 'this schema'} is a {row['status']} — only a "
                "committed schema can claim a file"
            )

        # The evidence still has to agree. A human may correct a name; nobody may
        # declare that a pipe-delimited file is readable by a comma schema.
        fp = json.loads(file_row["fingerprint_json"])
        structure = fingerprint.structure_fingerprint(fp)
        if structure != row["structure_fingerprint"]:
            raise Invalid(
                f"{file_row['original_filename']} has structure {structure or 'none'}, "
                f"but this schema reads {row['structure_fingerprint']}"
            )
        if fingerprint.file_format(fp) != row["file_format"]:
            raise Invalid(
                f"{file_row['original_filename']} is "
                f"{fingerprint.file_format(fp)}, but this schema reads {row['file_format']}"
            )

        if add_pattern:
            _require_valid_regex(add_pattern)
            if re.fullmatch(add_pattern, file_row["original_filename"]) is None:
                raise Invalid(
                    f"{add_pattern} does not match {file_row['original_filename']} — "
                    "a pattern added here should at least claim the file it came from"
                )
            patterns = filename_patterns(row)
            if add_pattern not in patterns:
                patterns.append(add_pattern)
                conn.execute(
                    "UPDATE input_schemas SET filename_patterns_json = ? WHERE id = ?",
                    (_dump_patterns(patterns), schema_id),
                )

        _set_file_claim(
            conn, file_id, InboxFileStatus.MATCHED, MatchMethod.HUMAN, schema_id
        )

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.MATCHED,
            object_type=EventObjectType.FILE,
            object_id=file_id,
            summary=(
                f"{event_service.actor_name(user)} matched {file_row['original_filename']} "
                f"to {row['system_name']}"
            ),
            detail={
                "input_schema_id": schema_id,
                "match_method": MatchMethod.HUMAN.value,
                "added_pattern": add_pattern,
            },
        )
        if add_pattern:
            event_service.record(
                conn,
                user=user,
                verb=EventVerb.EDITED,
                object_type=EventObjectType.INPUT_SCHEMA,
                object_id=schema_id,
                summary=f"{row['system_name']} also claims files matching {add_pattern}",
                detail={"added_pattern": add_pattern,
                        "learned_from": file_row["original_filename"]},
            )
            # The new rule is retroactive: anything else already waiting that this
            # pattern claims should not need a second trip through the same dialog.
            rematch_unclaimed(conn)

        return _input_row(conn, schema_id)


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
        if not _any_pattern_matches(candidate, filename):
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
        _set_file_claim(
            conn, file_id, InboxFileStatus.MATCHED, MatchMethod.PATTERN_STRUCTURE,
            schema["id"],
        )
        return InboxFileStatus.MATCHED.value, MatchMethod.PATTERN_STRUCTURE.value

    conn.execute(
        "UPDATE inbox_files SET match_method = ?, match_confidence = NULL WHERE id = ?",
        (MatchMethod.NONE.value, file_id),
    )
    return InboxFileStatus.FINGERPRINTED.value, MatchMethod.NONE.value
