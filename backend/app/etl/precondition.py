"""PRECONDITION — apply `precondition_sql` as a filtered view and report `rows_kept`.

A view, not a table: the filter is a WHERE clause over rows already in memory, and
copying 11,204 of 12,003 rows to disk to avoid re-evaluating a comparison is the wrong
trade. The count is taken once and stored on the job, because §3.11's three counters are
what answer "where did my rows go".
"""

from __future__ import annotations

from typing import Any

from .errors import StepError
from .importer import SOURCE_TABLE

KEPT_VIEW = "kept"


def run(con: Any, precondition_sql: str | None) -> int:
    """Create `kept` and return how many rows survived. No precondition is not a special
    case — the view is still created, so MAP has exactly one thing to read from."""
    where = (precondition_sql or "").strip() or "TRUE"
    try:
        con.execute(f"CREATE OR REPLACE VIEW {KEPT_VIEW} AS SELECT * FROM {SOURCE_TABLE} WHERE ({where})")
        return con.execute(f"SELECT COUNT(*) FROM {KEPT_VIEW}").fetchone()[0]
    except Exception as exc:
        raise StepError(
            _first_line(exc), payload={"precondition_sql": where}
        ) from exc


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else exc.__class__.__name__
