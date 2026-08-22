"""SQLite connection factory.

Every connection must set `PRAGMA foreign_keys = ON` (SQLite defaults it off) and the
database must be opened in `journal_mode = WAL` — the job workers, the scheduler, and
the API all touch app.db concurrently (§3.0, §3.15).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ..core import config

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    """Open a connection with the pragmas §3.0 requires.

    `foreign_keys` is per-connection and off by default — forgetting it doesn't
    error, it silently gives you no referential integrity. `journal_mode` is a
    property of the file and persists, but setting it here means a fresh app.db
    is WAL from its first write rather than after someone remembers.
    """
    path = db_path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path, isolation_level=None)  # autocommit; we manage txns
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")  # ride out a job worker's writes
    return conn


# Columns added to a table that already existed. CREATE TABLE IF NOT EXISTS is a no-op
# on an existing table, so a column appended to schema.sql never reaches a developer's
# app.db — it silently stays missing until a query fails. SQLite has no
# ADD COLUMN IF NOT EXISTS, and a failed ALTER aborts the whole executescript, so the
# check lives here instead. Each addition must be NULL-defaulted, which every one of
# these is.
_ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    # (§3.5) the three the schema slice unblocked
    ("inbox_files", "match_method",
     "TEXT CHECK (match_method IS NULL OR match_method IN "
     "('pattern+structure','agent','human','none'))"),
    ("inbox_files", "match_confidence", "REAL"),
    ("inbox_files", "input_schema_id",
     "INTEGER REFERENCES input_schemas(id) ON DELETE SET NULL"),
    # One naming convention per feed was the assumption; a vendor changing its date
    # format broke it. The single-pattern column is migrated into this one below.
    ("input_schemas", "filename_patterns_json", "TEXT"),
    # Generated files can be purged without deleting the job's audit trail.
    ("jobs", "output_purged_at", "TEXT"),
    # agent-design_v1 §9 — the columns `identify`'s alignment claimed for this field.
    ("mappings", "source_fields_json", "TEXT"),
)


def _add_missing_columns(conn: sqlite3.Connection) -> list[str]:
    """Bring an existing app.db up to schema.sql. Returns what it added, so a caller
    that cares can log it; a fresh database returns nothing because CREATE TABLE
    already included every column."""
    added: list[str] = []
    for table, column, ddl in _ADDED_COLUMNS:
        present = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not present:                      # table itself is gone: not our problem
            continue
        if column not in present:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            added.append(f"{table}.{column}")
    return added


def _make_input_master_optional(conn: sqlite3.Connection) -> None:
    """Migrate older local databases whose input target was required.

    SQLite cannot drop a NOT NULL constraint in place, so the one affected table is
    rebuilt. The application only permits a NULL target while the input schema is a
    draft; committing still requires a real master schema.
    """
    columns = {row["name"]: row for row in conn.execute("PRAGMA table_info(input_schemas)")}
    if not columns or not columns["master_schema_id"]["notnull"]:
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(
            """
            BEGIN;
            CREATE TABLE input_schemas_new (
              id                    INTEGER PRIMARY KEY,
              system_name           TEXT UNIQUE,
              master_schema_id      INTEGER REFERENCES master_schemas(id) ON DELETE RESTRICT,
              vendor                TEXT NOT NULL,
              version               INTEGER NOT NULL DEFAULT 1,
              status                TEXT NOT NULL DEFAULT 'draft'
                                      CHECK (status IN ('draft','committed','archived')),
              file_format           TEXT NOT NULL CHECK (file_format IN ('csv','parquet','fixed')),
              delimiter             TEXT,
              quote_char            TEXT,
              has_header            INTEGER DEFAULT 1 CHECK (has_header IN (0,1)),
              skip_rows             INTEGER NOT NULL DEFAULT 0,
              encoding              TEXT NOT NULL DEFAULT 'utf-8',
              row_width             INTEGER,
              ncols                 INTEGER,
              structure_fingerprint TEXT,
              filename_pattern      TEXT,
              precondition_sql      TEXT,
              autonomy_override     TEXT,
              source_file_id        INTEGER REFERENCES inbox_files(id) ON DELETE SET NULL,
              created_by            INTEGER REFERENCES users(id),
              created_at            TEXT NOT NULL,
              committed_at          TEXT,
              committed_by          INTEGER REFERENCES users(id)
            );
            INSERT INTO input_schemas_new
              SELECT id, system_name, master_schema_id, vendor, version, status,
                     file_format, delimiter, quote_char, has_header, skip_rows, encoding,
                     row_width, ncols, structure_fingerprint, filename_pattern,
                     precondition_sql, autonomy_override, source_file_id, created_by,
                     created_at, committed_at, committed_by
                FROM input_schemas;
            DROP TABLE input_schemas;
            ALTER TABLE input_schemas_new RENAME TO input_schemas;
            CREATE UNIQUE INDEX ux_input_lineage_version
              ON input_schemas(vendor, master_schema_id, structure_fingerprint, version)
              WHERE status IN ('committed','archived');
            CREATE INDEX ix_input_schemas_live ON input_schemas(status, vendor);
            COMMIT;
            """
        )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _fold_filename_pattern_into_list(conn: sqlite3.Connection) -> int:
    """Migrate `filename_pattern` (one regex) into `filename_patterns_json` (a list).

    Runs after `_make_input_master_optional`, which rebuilds the table from the older
    DDL and would otherwise hand back the column this removes.

    The old column is dropped once its contents are safely in the new one, because two
    places to look for a schema's naming rule is one too many: whichever the matcher
    stops reading is the one that silently goes stale.
    """
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(input_schemas)")}
    if "filename_pattern" not in columns:
        return 0

    moved = 0
    for row in conn.execute(
        "SELECT id, filename_pattern FROM input_schemas "
        " WHERE filename_pattern IS NOT NULL AND filename_patterns_json IS NULL"
    ).fetchall():
        conn.execute(
            "UPDATE input_schemas SET filename_patterns_json = ? WHERE id = ?",
            (json.dumps({"patterns": [row["filename_pattern"]]}), row["id"]),
        )
        moved += 1

    # 3.35 is where SQLite learned DROP COLUMN. Below it the stale column simply stays;
    # nothing reads it, and rebuilding the table to remove one unused field is not worth
    # the risk on a database old enough to be on that version.
    if sqlite3.sqlite_version_info >= (3, 35):
        conn.execute("ALTER TABLE input_schemas DROP COLUMN filename_pattern")
    return moved


def init_db(db_path: Path | None = None) -> Path:
    """Apply schema.sql, then add any column an older app.db predates. Idempotent —
    every statement is IF NOT EXISTS and every ALTER is guarded."""
    path = db_path or config.DB_PATH
    conn = connect(path)
    try:
        conn.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
        _add_missing_columns(conn)
        _make_input_master_optional(conn)
        _fold_filename_pattern_into_list(conn)
    finally:
        conn.close()
    return path


@contextmanager
def transaction(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """One connection, one transaction, rolled back on exception."""
    conn = connect(db_path)
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


@contextmanager
def read(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """One connection, closed on the way out, with no transaction around it.

    `transaction`'s read-only sibling. Every caller that only selects was writing the
    `connect()` / `try` / `finally: conn.close()` triple by hand — a dozen of them —
    and one forgotten `finally` is a connection leaked for the life of the process.

    Deliberately not `transaction`: SQLite in WAL mode gives a bare connection a
    consistent read without BEGIN, and wrapping a `GET` in an explicit transaction only
    adds a lock for the reader to hold.
    """
    conn = connect(db_path)
    try:
        yield conn
    finally:
        conn.close()
