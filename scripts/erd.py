#!/usr/bin/env python3
"""Generate docs/erd.md — a Mermaid ER diagram, read out of schema.sql by SQLite.

Why generate rather than draw: a hand-kept diagram is a second source of truth that
drifts the first time a column moves, and a GUI's auto-ERD gets the parts that matter
here wrong. This schema leans on things those tools do not render — four separate
foreign keys into `users`, a deliberately *undeclared* polymorphic link on `events`,
and two partial unique indexes that carry real business rules (§3.6, §3.8). An
unlabelled line between two boxes cannot tell you which of `created_by` and
`committed_by` it is.

Why an in-memory database rather than data/app.db: SQLite's own parser is the only
thing that reads this DDL without guessing, and pointing it at schema.sql means the
diagram describes the schema as committed — not whatever a laptop's app.db drifted to,
and it still works when there is no app.db at all.

    .venv/bin/python scripts/erd.py            # writes docs/erd.md
    .venv/bin/python scripts/erd.py --stdout   # prints, writes nothing
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "backend" / "app" / "db" / "schema.sql"
OUT = ROOT / "docs" / "erd.md"

#: Every table §3 specifies, in its order. The preamble names what is missing by
#: subtracting the tables SQLite actually found, so a table landing in schema.sql
#: updates the sentence about it. The hand-written list this replaces did not: it went
#: on calling `jobs`, `job_events` and `job_overrides` unbuilt for a whole slice after
#: they were built, in a file whose header says not to edit it by hand.
SPECIFIED = (
    "users", "default_settings", "events", "inbox_files", "master_schemas",
    "master_fields", "input_schemas", "input_fields", "mappings", "jobs",
    "job_events", "ai_interventions", "job_overrides",
)


def load(schema_sql: Path) -> sqlite3.Connection:
    """Apply the DDL to a throwaway database. PRAGMA journal_mode = WAL at the top of
    the file is a no-op against :memory: and does not fail, so the script runs the real
    file rather than a filtered copy of it."""
    con = sqlite3.connect(":memory:")
    con.executescript(schema_sql.read_text())
    return con


def tables(con: sqlite3.Connection) -> list[str]:
    """Definition order, not alphabetical: schema.sql is written as a narrative — auth,
    then intake, then the schema tables — and sorting the boxes by name discards that."""
    return [
        r[0]
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
        )
    ]


def unique_columns(con: sqlite3.Connection, table: str) -> set[str]:
    """Columns carrying a single-column UNIQUE. Partial indexes are excluded on
    purpose: `ux_master_name_committed` makes a name unique *among committed rows*,
    which is not what a UK marker beside `name` would say."""
    out: set[str] = set()
    for idx in con.execute(f'PRAGMA index_list("{table}")'):
        name, unique, partial = idx[1], idx[2], (idx[4] if len(idx) > 4 else 0)
        if not unique or partial:
            continue
        cols = [r[2] for r in con.execute(f'PRAGMA index_info("{name}")')]
        if len(cols) == 1:
            out.add(cols[0])
    return out


def mermaid_type(declared: str) -> str:
    """Mermaid's attribute grammar takes a bare word. Everything here is INTEGER /
    TEXT / REAL, but a future DECIMAL(12,2) would otherwise break the render."""
    return re.sub(r"\W+", "_", declared).strip("_") or "ANY"


def entity(con: sqlite3.Connection, table: str) -> list[str]:
    cols = list(con.execute(f'PRAGMA table_info("{table}")'))
    fks = {fk[3]: fk for fk in con.execute(f'PRAGMA foreign_key_list("{table}")')}
    uks = unique_columns(con, table)

    lines = [f"    {table} {{"]
    for _, name, decl, notnull, _default, pk in cols:
        keys = "PK" if pk else "FK" if name in fks else "UK" if name in uks else ""
        # The nullable column is the one worth marking, not the NOT NULL one: this
        # schema is mostly NOT NULL, so the exceptions are the shorter list — and they
        # are exactly what makes the optional relationships below optional.
        note = "" if pk or notnull else ' "null"'
        lines.append(f"        {mermaid_type(decl)} {name}{' ' + keys if keys else ''}{note}".rstrip())
    lines.append("    }")
    return lines


def relationships(con: sqlite3.Connection) -> list[str]:
    """One labelled edge per declared foreign key — never merged. Four of these land on
    `users`, and which column each one is *is* the information.

    Cardinality is read, not assumed: the parent side is `||` (exactly one) for a NOT
    NULL foreign key and `|o` (zero or one) when it is nullable, and the child side is
    `o|` when that column is UNIQUE — one row at most — and `o{` otherwise.
    """
    out: list[str] = []
    for table in tables(con):
        notnull = {r[1]: r[3] for r in con.execute(f'PRAGMA table_info("{table}")')}
        uks = unique_columns(con, table)
        for fk in con.execute(f'PRAGMA foreign_key_list("{table}")'):
            parent, child_col, on_delete = fk[2], fk[3], fk[6]
            left = "||" if notnull.get(child_col) else "|o"
            right = "o|" if child_col in uks else "o{"
            action = on_delete.lower().replace(" ", " ")
            label = child_col if action in ("", "no action") else f"{child_col} · {action}"
            out.append(f"    {parent} {left}--{right} {table} : \"{label}\"")
    return out


def _unbuilt(con: sqlite3.Connection) -> str:
    """The "specified but not yet built" clause, or nothing once nothing is."""
    missing = [t for t in SPECIFIED if t not in set(tables(con))]
    if not missing:
        return ""
    names = ", ".join(f"`{t}`" for t in missing[:-1])
    names = f"{names} and `{missing[-1]}`" if names else f"`{missing[-1]}`"
    is_are = "is" if len(missing) == 1 else "are"
    they = "it is" if len(missing) == 1 else "they are"
    return (
        f"Partial by design (§3): {names} {is_are} specified but not yet built, "
        f"so {they} not here. "
    )


def render(con: sqlite3.Connection) -> str:
    body = ["erDiagram"]
    for table in tables(con):
        body += entity(con, table)
        body.append("")
    edges = relationships(con)
    body += edges
    fk_count = len(edges)
    return "\n".join([
        "<!-- Generated by scripts/erd.py from backend/app/db/schema.sql. Do not edit by",
        "     hand: `make erd` regenerates it, and any manual change is lost there. -->",
        "",
        "# app.db — entity relationships",
        "",
        f"{len(tables(con))} tables, {fk_count} declared foreign keys, read out of "
        "`backend/app/db/schema.sql` by SQLite itself.",
        "",
        _unbuilt(con) + "`events.object_id` is polymorphic across seven tables and "
        "deliberately carries no foreign key — the service layer owns that integrity — "
        "so no edge is drawn for it.",
        "",
        "```mermaid",
        "\n".join(body).rstrip(),
        "```",
        "",
        "## Rules the diagram cannot draw",
        "",
        "| Rule | Where | Meaning |",
        "|---|---|---|",
        "| `ux_master_name_committed` | `master_schemas(name) WHERE status='committed'` "
        "| Any number of drafts may share a name; exactly one committed row may |",
        "| `ux_input_lineage_version` | `input_schemas(vendor, master_schema_id, "
        "structure_fingerprint, version) WHERE status IN ('committed','archived')` "
        "| Two concurrent commits of one lineage fail rather than minting two v3s |",
        "| `UNIQUE(input_schema_id, master_field_id)` | `mappings` "
        "| The junction row: one expression per target field per input schema |",
        "| `UNIQUE(master_schema_id, ord)` | `master_fields` "
        "| Output column order; reordering is a transactional swap |",
        "",
    ])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stdout", action="store_true", help="print instead of writing")
    args = ap.parse_args()

    con = load(SCHEMA)
    text = render(con)
    if args.stdout:
        print(text)
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
