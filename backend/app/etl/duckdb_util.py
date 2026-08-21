"""DuckDB helpers: per-job work.duckdb lifecycle, and expression syntax checking via
PREPARE — the same call behind POST /mappings/check and the check_sql agent tool.

The checker exists because a mapping expression is user- and agent-authored SQL that
will not run until a job does. Storing it unchecked means a syntax error surfaces as a
failed import at 09:41 on stage; checking it at edit time makes the same error a red
badge in the grid. §3.10's `syntax_ok` caches the answer.

PREPARE, not EXECUTE: it binds and plans the expression — catching unknown columns,
unknown functions, and bad syntax — without evaluating it against a single row. The
preview path below does run, but only over one row of the sample.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Every column is bound as VARCHAR because that is how IMPORT reads them (§3.9): the
# mapping expression is the thing that casts. Checking against a guessed type would
# reject TRY_CAST(paid_amt AS DECIMAL) for a column DuckDB sniffed as DOUBLE.
_COLUMN_TYPE = "VARCHAR"


@dataclass(frozen=True)
class CheckResult:
    """`ok` is what §3.10 caches as `syntax_ok`. `error` is DuckDB's own message —
    shown verbatim in the Studio, because ours would say less."""

    ok: bool
    error: str | None = None
    preview: str | None = None


def _ident(name: str) -> str:
    """Quote an identifier. Column names come from vendor header rows, which contain
    spaces, hyphens, and the occasional quote."""
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _null_source(columns: list[str]) -> str:
    """A one-row relation with the right column names and no data. Enough to bind an
    expression against, and it needs no file on disk."""
    if not columns:
        return "(SELECT 1) AS _empty"
    cols = ", ".join(f"NULL::{_COLUMN_TYPE} AS {_ident(c)}" for c in columns)
    return f"(SELECT {cols}) AS _src"


def _sample_source(sample_path: Path, columns: list[str]) -> str:
    """The first row of the file this schema was drafted from. read_csv with
    all_varchar matches IMPORT's behaviour, and the sample is always CSV — even for a
    parquet original, since that is what write_sample lands (§3.5)."""
    return (
        f"(SELECT * FROM read_csv({_literal(str(sample_path))}, "
        f"all_varchar=true, header=true) LIMIT 1) AS _src"
    )


def _rejected(expression: str) -> CheckResult | None:
    """What disqualifies an expression before DuckDB ever sees it, or None.

    §3.10: an expression, never a statement. The engine wraps it as `<expr> AS
    <field>`, so a `;` here would let one mapping smuggle in a second statement. Both
    checkers apply the same two rules, and applied them as their own copies.
    """
    if not expression:
        return CheckResult(ok=False, error="expression is empty")
    if ";" in expression:
        return CheckResult(ok=False, error="expression may not contain ';'")
    return None


def check_expression(
    expression: str,
    columns: list[str],
    *,
    sample_path: Path | None = None,
) -> CheckResult:
    """Validate one scalar expression against a set of input column names.

    With `sample_path`, the expression is also evaluated over row 1 and the result
    comes back as `preview` — the difference between "this parses" and "this produces
    1985-03-14 from 03141985", which is the question a human actually has.
    """
    expr = (expression or "").strip()
    if (rejected := _rejected(expr)) is not None:
        return rejected

    import duckdb

    con = duckdb.connect(":memory:")
    try:
        if sample_path is not None and sample_path.exists():
            try:
                row = con.execute(
                    f"SELECT ({expr}) AS _out FROM {_sample_source(sample_path, columns)}"
                ).fetchone()
            except Exception as exc:
                return CheckResult(ok=False, error=_message(exc))
            value = None if row is None or row[0] is None else str(row[0])
            return CheckResult(ok=True, preview=value)

        try:
            con.execute(f"PREPARE _chk AS SELECT ({expr}) AS _out FROM {_null_source(columns)}")
        except Exception as exc:
            return CheckResult(ok=False, error=_message(exc))
        return CheckResult(ok=True)
    finally:
        con.close()


def check_precondition(
    expression: str,
    columns: list[str],
    *,
    sample_path: Path | None = None,
) -> CheckResult:
    """§3.8's `precondition_sql` — a bare WHERE expression, so it is checked in WHERE
    position rather than SELECT position. `paid_amt > 0` binds either way, but
    `status_cd IN ('A','B')` returning a BOOLEAN only means something here.

    No preview: a WHERE clause has no value to show, only a verdict.
    """
    expr = (expression or "").strip()
    if (rejected := _rejected(expr)) is not None:
        return rejected

    import duckdb

    source = (
        _sample_source(sample_path, columns)
        if sample_path is not None and sample_path.exists()
        else _null_source(columns)
    )
    con = duckdb.connect(":memory:")
    try:
        con.execute(f"PREPARE _chk AS SELECT 1 FROM {source} WHERE ({expr})")
    except Exception as exc:
        return CheckResult(ok=False, error=_message(exc))
    finally:
        con.close()
    return CheckResult(ok=True)


#: The checker wraps the sample in `... AS _src`, so DuckDB names its suggestions
#: `_src.member_id`. Nobody can type that — the expression is written against the bare
#: column name — so the alias comes off before the message is shown.
_SRC_ALIAS = re.compile(r"\b_src\.")


def _message(exc: Exception) -> str:
    """DuckDB writes three things: what went wrong, often what you probably meant, and
    a LINE/caret block pointing into SQL the user never typed. Keep the first two.

    Only the first line used to survive, which threw away the most useful sentence in
    the whole message: `Candidate bindings: "member_id"` answers a mistyped column
    outright, and `Did you mean "cosh"?` does the same for a function. The pointer block
    is still dropped — it indexes into the generated statement, not into what was typed
    in the box.
    """
    text = str(exc).strip()
    if not text:
        return exc.__class__.__name__

    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("LINE "):
            break
        kept.append(_SRC_ALIAS.sub("", stripped))
    return " ".join(kept)


def sql_expression_columns(fields: list[dict[str, Any]]) -> list[str]:
    """The column vocabulary an expression may reference: input_fields.name in ord
    order. Kept here so the checker's caller never has to know that shape."""
    return [f["name"] for f in sorted(fields, key=lambda f: f["ord"])]
