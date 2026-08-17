"""SQLite connection factory.

Every connection must set `PRAGMA foreign_keys = ON` (SQLite defaults it off) and the
database must be opened in `journal_mode = WAL` — the watcher thread, job worker, and
API all touch app.db concurrently (§3.0, §3.15).
"""
