"""VALIDATE — `regexp_matches` per master field with a regex, plus NULL checks on
required fields, collecting offending rows for the agent's evidence bundle (§3.13).

Checked against the *mapped* table, not the source: the question is whether the output
is right, and a `dob` that fails `^\\d{4}-\\d{2}-\\d{2}$` is a statement about what the
expression produced, not about what the vendor sent. The raw input behind the failures
is gathered separately, because `fix_issue` needs both to rewrite an expression.
"""

from __future__ import annotations

from typing import Any

from ..models.enums import ErrorClass
from .duckdb_util import _ident, _literal
from .errors import StepError
from .mapper import MAPPED_TABLE

#: Enough for a person to see the shape of the problem and for the agent to infer a
#: format, and few enough that a wholly-broken column does not write a novel into
#: payload_json.
SAMPLE_FAILURES = 5


def _failure_report(con: Any, field: dict[str, Any]) -> dict[str, Any] | None:
    """One field's verdict, or None when it passes.

    NULL and regex are separate tests reported as one: a required column that is half
    empty and half malformed is one broken mapping, and splitting it into two issue keys
    would spend the retry budget twice on the same fix.
    """
    name = field["name"]
    column = _ident(name)
    required = bool(field["required"])
    regex = field["regex"]

    checks = []
    if required:
        checks.append(f"{column} IS NULL")
    if regex:
        # A NULL in an optional column is not a regex failure — regexp_matches returns
        # NULL there, and calling that a mismatch would fail every sparse column.
        checks.append(f"({column} IS NOT NULL AND NOT regexp_matches(CAST({column} AS VARCHAR), {_literal(regex)}))")
    if not checks:
        return None

    predicate = " OR ".join(checks)
    total = con.execute(f"SELECT COUNT(*) FROM {MAPPED_TABLE}").fetchone()[0]
    failed = con.execute(
        f"SELECT COUNT(*) FROM {MAPPED_TABLE} WHERE {predicate}"
    ).fetchone()[0]
    if not failed:
        return None

    offending = [
        "NULL" if row[0] is None else str(row[0])
        for row in con.execute(
            f"SELECT CAST({column} AS VARCHAR) FROM {MAPPED_TABLE} WHERE {predicate} "
            f"LIMIT {SAMPLE_FAILURES}"
        ).fetchall()
    ]
    nulls = con.execute(
        f"SELECT COUNT(*) FROM {MAPPED_TABLE} WHERE {column} IS NULL"
    ).fetchone()[0] if required else 0

    return {
        "field": name,
        "rows_checked": total,
        "rows_failed": failed,
        "nulls": nulls,
        "regex": regex,
        "offending": offending,
        # The expression that produced these values. VALIDATE has no configuration of
        # its own, so this is the thing a fix would rewrite — and a required column full
        # of NULLs is far more often a cast that could not parse its input than a vendor
        # sending blanks.
        "expression_sql": field.get("expression_sql"),
        # The class the retry budget is counted against: an empty required column and a
        # misformatted one need different fixes, so they are different issues.
        "error_class": (
            ErrorClass.NULL_IN_REQUIRED if required and nulls == failed
            else ErrorClass.REGEX_FAIL
        ),
    }


def run(con: Any, master_fields: list[dict[str, Any]]) -> None:
    """Raise on the first failing field, in output-column order.

    First rather than all: the engine hands one issue at a time to the fix loop, and a
    field's fix often changes the next field's verdict — a wrong date format usually
    means the expression, not the data.
    """
    for field in sorted(master_fields, key=lambda f: f["ord"]):
        report = _failure_report(con, field)
        if report is None:
            continue
        raise StepError(
            _message(report),
            field=report["field"],
            error_class=report["error_class"],
            payload=report,
        )


def _message(report: dict[str, Any]) -> str:
    """The timeline's one-liner, composed here because this is where the numbers are."""
    field, failed, checked = report["field"], report["rows_failed"], report["rows_checked"]
    if report["error_class"] is ErrorClass.NULL_IN_REQUIRED:
        return f"{field}: {failed:,}/{checked:,} rows are empty and the field is required"
    return f"{field}: {failed:,}/{checked:,} rows fail {report['regex']}"
