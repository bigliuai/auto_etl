"""SQLite connection factory.

Every connection must set `PRAGMA foreign_keys = ON` (SQLite defaults it off) and the
database must be opened in `journal_mode = WAL` — the job workers, the scheduler, and
the API all touch app.db concurrently (§3.0, §3.15).
"""

from __future__ import annotations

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


def init_db(db_path: Path | None = None) -> Path:
    """Apply schema.sql. Idempotent — every statement is IF NOT EXISTS."""
    path = db_path or config.DB_PATH
    conn = connect(path)
    try:
        conn.executescript(_SCHEMA_PATH.read_text(encoding="utf-8"))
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
