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

from .errors import StepError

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


def _sample_source(sample_path: Path, schema: dict[str, Any], limit: int = 1) -> str | None:
    """The first `limit` rows of the file this schema was drafted from, read the way
    the schema says to read it. None when it cannot be read that way at all.

    Through IMPORT's own reader, not a `read_csv(sample, header=true)` of its own. The
    names DuckDB finds in the header row are what the vendor typed — `Member Nbr` —
    while §3.9 stores the legal identifier the expressions are written against —
    `member_nbr`. Letting the file name its own columns meant every mapping over a
    vendor header failed its check with `Referenced column "member_nbr" not found in
    FROM clause`, and `set_mapping` cached that as `syntax_ok = 0` — a red ✗ in the
    grid and an `expression does not compile` line in the commit gate's blocking list,
    for SQL that was right all along. The delimiter was sniffed rather
    than read off the schema for the same reason, and a headerless file lost row 1 to a
    header it does not have. IMPORT imposes the field list on the file; so does this.

    `limit` defaults to 1 — `check_expression`'s row-1 preview — and is widened only by
    `preview_expression` (§5.2), which needs up to 20 rows to catch what row 1 hides.
    """
    from .importer import sample_sql   # local: importer imports this module's quoting

    try:
        return f"({sample_sql(sample_path, schema)} LIMIT {int(limit)}) AS _src"
    except StepError:
        # A fixed-width draft whose widths nobody has filled in yet has no way to be
        # sliced. Bind against the names alone rather than refuse to answer.
        return None


def _reads(con: Any, source: str) -> bool:
    """Does this relation open at all? Asked before an expression is run against it, so
    that a sample the schema can no longer parse — a delimiter edited to the wrong
    character, a field list out of step with the file — degrades to a bind-only check
    instead of reporting the file's problem as the expression's."""
    try:
        con.execute(f"SELECT 1 FROM {source}").fetchone()
    except Exception:
        return False
    return True


def _bind_source(
    con: Any, schema: dict[str, Any], sample_path: Path | None, *, limit: int = 1
) -> tuple[str, bool]:
    """(relation, is_live). Live means it carries real rows, so the expression can be
    evaluated rather than only planned — the difference between "this parses" and "this
    produces 1985-03-14 from 03141985"."""
    if sample_path is not None and sample_path.exists():
        sample = _sample_source(sample_path, schema, limit=limit)
        if sample is not None and _reads(con, sample):
            return sample, True
    return _null_source(sql_expression_columns(schema.get("fields") or [])), False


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
    schema: dict[str, Any],
    *,
    sample_path: Path | None = None,
) -> CheckResult:
    """Validate one scalar expression against an input schema.

    The schema, not a bare list of column names: the names are only half of what the
    check needs. The other half is how the file they came from is read, and a checker
    that has the names but guesses the reading is a checker that can disagree with the
    job — which is what `_sample_source` documents.

    With `sample_path`, the expression is also evaluated over row 1 and the result
    comes back as `preview` — the question a human actually has.
    """
    expr = (expression or "").strip()
    if (rejected := _rejected(expr)) is not None:
        return rejected

    import duckdb

    con = duckdb.connect(":memory:")
    try:
        source, live = _bind_source(con, schema, sample_path)
        if live:
            try:
                row = con.execute(f"SELECT ({expr}) AS _out FROM {source}").fetchone()
            except Exception as exc:
                return CheckResult(ok=False, error=_message(exc))
            value = None if row is None or row[0] is None else str(row[0])
            return CheckResult(ok=True, preview=value)

        try:
            con.execute(f"PREPARE _chk AS SELECT ({expr}) AS _out FROM {source}")
        except Exception as exc:
            return CheckResult(ok=False, error=_message(exc))
        return CheckResult(ok=True)
    finally:
        con.close()


def preview_expression(
    expression: str,
    schema: dict[str, Any],
    master_field: dict[str, Any],
    *,
    sample_path: Path | None = None,
    rows: int = 20,
) -> dict[str, Any]:
    """Design §5.2: run `expression` over up to `rows` sample rows and verdict each
    output against `master_field`'s regex — the question `check_expression`'s row-1
    preview cannot answer, because row 2 is where the blank and the two-digit year
    live.

    The verdict predicate is `validator._failure_report`'s, not a second one written
    in Python `re`: a required NULL fails, and a non-NULL value fails only when it does
    not `regexp_matches` the regex, so what passes here is what will pass VALIDATE.
    """
    expr = (expression or "").strip()
    if (rejected := _rejected(expr)) is not None:
        return {"ok": False, "error": rejected.error}

    import duckdb

    con = duckdb.connect(":memory:")
    try:
        source, live = _bind_source(con, schema, sample_path, limit=rows)
        if not live:
            return {"ok": False, "error": "no sample rows available to preview against"}

        input_cols = sql_expression_columns(schema.get("fields") or [])
        in_alias = {c: f"in__{c}" for c in input_cols}
        select_cols = ", ".join(
            f"{_ident(c)} AS {_ident(alias)}" for c, alias in in_alias.items()
        )
        regex = master_field.get("regex")
        required = bool(master_field.get("required"))
        out_expr = f"({expr})"

        checks = []
        if required:
            checks.append(f"{out_expr} IS NULL")
        if regex:
            checks.append(
                f"({out_expr} IS NOT NULL AND "
                f"NOT regexp_matches(CAST({out_expr} AS VARCHAR), {_literal(regex)}))"
            )
        fail_expr = " OR ".join(checks) if checks else "FALSE"

        sql = (
            f"SELECT {select_cols}{', ' if select_cols else ''}"
            f"CAST({out_expr} AS VARCHAR) AS _out, ({fail_expr}) AS _fail "
            f"FROM {source} LIMIT {int(rows)}"
        )
        try:
            rows_out = con.execute(sql).fetchall()
            colnames = [d[0] for d in con.description]
        except Exception as exc:
            return {"ok": False, "error": _message(exc)}
    finally:
        con.close()

    values, passed = [], 0
    for record in rows_out:
        row = dict(zip(colnames, record))
        fail = bool(row.pop("_fail"))
        out = row.pop("_out")
        inputs = {alias[len("in__"):]: v for alias, v in row.items()}
        ok = not fail
        passed += ok
        values.append({"in": inputs, "out": out, "ok": ok})

    return {
        "ok": True,
        "rows": len(values),
        "pass": passed,
        "fail": len(values) - passed,
        "regex": regex,
        "values": values,
    }


def check_precondition(
    expression: str,
    schema: dict[str, Any],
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

    con = duckdb.connect(":memory:")
    try:
        source, _ = _bind_source(con, schema, sample_path)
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
