"""MAP — build one SELECT from the mappings rows, each as `<expr> AS <master_field>`.

One statement for the whole shape rather than a column at a time: DuckDB plans it once,
and a partially-mapped table is not a state anything downstream should be able to see.
The per-field granularity §3.11 tracks in `current_field` is for *reporting* which field
a failure belongs to, which this recovers by re-running the offending expression alone.
"""

from __future__ import annotations

from typing import Any

from .duckdb_util import _ident
from .errors import StepError
from .precondition import KEPT_VIEW

MAPPED_TABLE = "mapped"


def build_select(mappings: list[dict[str, Any]]) -> str:
    """`SELECT CAST((<expr>) AS VARCHAR) AS "member_id", … FROM kept`, in `ord` order.

    An unmapped field is `NULL`, not an omission. The commit gate (§3.10) already
    refuses a *required* field with no expression, so anything still blank here is
    optional — and the output shape has to match the master schema whether or not this
    vendor supplies every column, or downstream consumers get a different table per
    vendor.

    Every column is cast to the master field's declared `dtype` (§3.7: "used verbatim
    in the export cast"). Without it the parquet's types are whatever each expression
    happened to return — a bare `NULL` types as INTEGER, `TRY_CAST(x AS DECIMAL)`
    landed as FLOAT — so two vendors feeding one master produced files that no longer
    shared a schema, which is the entire thing a master schema is for.

    A strict `CAST`, not `TRY_CAST`: a value the declared type cannot hold is a real
    problem with the mapping, and failing here names the field (`cast_error`) instead
    of quietly writing a NULL for VALIDATE to report three steps later as an empty
    required column. Expressions that *expect* unparseable input already say so
    themselves, with their own `TRY_CAST`.
    """
    if not mappings:
        raise StepError("schema has no mapped fields, so there is nothing to select")

    columns = [_column_sql(m) for m in sorted(mappings, key=lambda m: m["ord"])]
    return f"SELECT {', '.join(columns)} FROM {KEPT_VIEW}"


def _column_sql(mapping: dict[str, Any]) -> str:
    """One output column. Shared with `_blame` so the statement that runs and the
    statement that assigns blame for its failure cannot differ — when they did, a cast
    error was reported against no field at all, because the bare expression re-run in
    isolation succeeded."""
    expression = (mapping.get("expression_sql") or "").strip() or "NULL"
    dtype = (mapping.get("dtype") or "VARCHAR").strip()
    return f"CAST(({expression}) AS {dtype}) AS {_ident(mapping['name'])}"


def run(con: Any, mappings: list[dict[str, Any]]) -> int:
    """Materialise `mapped` and return its row count."""
    select = build_select(mappings)
    try:
        con.execute(f"CREATE OR REPLACE TABLE {MAPPED_TABLE} AS {select}")
    except Exception as exc:
        field = _blame(con, mappings, exc)
        failed = next((mapping for mapping in mappings if mapping["name"] == field), None)
        raise StepError(
            _first_line(exc),
            field=field,
            payload={
                "sql": select,
                "expression_sql": failed.get("expression_sql") if failed else None,
                "dtype": failed.get("dtype") if failed else None,
            },
        ) from exc
    return con.execute(f"SELECT COUNT(*) FROM {MAPPED_TABLE}").fetchone()[0]


def _blame(con: Any, mappings: list[dict[str, Any]], exc: Exception) -> str | None:
    """Which field's expression broke the statement.

    DuckDB reports the failure against the whole SELECT, and "the mapping SELECT failed"
    is not something a human or an agent can act on — `fix_issue` needs a target. So each
    expression is re-run alone against one row until one of them reproduces the error.
    Only on the failure path, and only ever a handful of one-row queries.
    """
    for mapping in sorted(mappings, key=lambda m: m["ord"]):
        try:
            # Whole table, not LIMIT 1: one bad row in ten thousand is the normal shape
            # of a cast failure, and a first row that happens to convert would clear an
            # expression that is about to fail the run.
            con.execute(f"SELECT {_column_sql(mapping)} FROM {KEPT_VIEW}").fetchall()
        except Exception:
            return mapping["name"]
    return None


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else exc.__class__.__name__
