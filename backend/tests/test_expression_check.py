"""DuckDB expression checking (§3.10, §4) — the call behind syntax_ok and /mappings/check."""

from __future__ import annotations

from pathlib import Path

from app.etl import duckdb_util

COLUMNS = ["claim_id", "member_id", "dob_raw", "paid_amt"]


def test_a_valid_expression_binds() -> None:
    result = duckdb_util.check_expression("UPPER(member_id)", COLUMNS)

    assert result.ok
    assert result.error is None


def test_an_unknown_column_is_caught_before_the_job_runs() -> None:
    """The whole point of checking at edit time: this would otherwise surface as a
    failed import in the middle of a demo."""
    result = duckdb_util.check_expression("UPPER(membr_id)", COLUMNS)

    assert not result.ok
    assert "membr_id" in result.error


def test_an_unknown_function_is_caught() -> None:
    result = duckdb_util.check_expression("NO_SUCH_FUNCTION(dob_raw)", COLUMNS)

    assert not result.ok


def test_a_constant_expression_is_legal() -> None:
    """§3.10 lists `'ACME'` as a valid mapping — a column the source does not carry
    but the master requires."""
    assert duckdb_util.check_expression("'ACME'", COLUMNS).ok


def test_a_statement_is_not_an_expression() -> None:
    """The engine wraps this as `<expr> AS <field>`, so a `;` would let one mapping
    smuggle a second statement into the generated SELECT."""
    result = duckdb_util.check_expression("member_id; DROP TABLE mappings", COLUMNS)

    assert not result.ok
    assert ";" in result.error


def test_an_empty_expression_is_not_ok() -> None:
    assert not duckdb_util.check_expression("   ", COLUMNS).ok


def test_columns_bind_as_varchar_whatever_they_look_like() -> None:
    """IMPORT reads everything as VARCHAR and lets the expression cast (§3.9), so the
    check has to bind them the same way or it would reject correct mappings."""
    assert duckdb_util.check_expression("TRY_CAST(paid_amt AS DECIMAL(12,2))", COLUMNS).ok
    assert duckdb_util.check_expression("strptime(dob_raw,'%m%d%Y')::DATE", COLUMNS).ok


def test_a_sample_turns_the_check_into_a_preview(tmp_path: Path) -> None:
    """"This parses" and "this produces 1985-03-14 from 03141985" are different
    questions, and the second is the one a human actually has (§2.2)."""
    sample = tmp_path / "1_head.csv"
    sample.write_text("member_id,dob_raw\nM100,03141985\n")

    result = duckdb_util.check_expression(
        "strptime(dob_raw,'%m%d%Y')::DATE", ["member_id", "dob_raw"], sample_path=sample
    )

    assert result.ok
    assert result.preview == "1985-03-14"


def test_a_preview_that_fails_on_real_data_is_not_ok(tmp_path: Path) -> None:
    """Binding is not the same as working. This one compiles against any column set
    and still cannot parse the values in the file."""
    sample = tmp_path / "2_head.csv"
    sample.write_text("member_id,dob_raw\nM100,not-a-date\n")

    result = duckdb_util.check_expression(
        "strptime(dob_raw,'%m%d%Y')::DATE", ["member_id", "dob_raw"], sample_path=sample
    )

    assert not result.ok


def test_a_precondition_is_checked_in_where_position() -> None:
    """§3.8 stores it as a bare WHERE expression (no WHERE keyword), so it is bound in
    WHERE position — `AND`/`OR` chains and IN-lists have to be legal there."""
    columns = COLUMNS + ["status_cd"]

    assert duckdb_util.check_precondition("status_cd <> 'VOID'", columns).ok
    assert duckdb_util.check_precondition("status_cd IN ('A','B')", columns).ok
    assert not duckdb_util.check_precondition("status_cd <> ", columns).ok


def test_a_numeric_comparison_needs_an_explicit_cast() -> None:
    """§3.9 has IMPORT read every column as VARCHAR and lets the expressions do the
    casting — so `paid_amt > 0`, which is the precondition §3.8 gives as its example,
    cannot bind here or at run time. DuckDB refuses VARCHAR vs INTEGER rather than
    guessing, and surfacing that at edit time is the entire reason this check exists."""
    assert not duckdb_util.check_precondition("paid_amt > 0", COLUMNS).ok
    assert duckdb_util.check_precondition(
        "TRY_CAST(paid_amt AS DECIMAL(12,2)) > 0", COLUMNS
    ).ok


def test_a_quoted_vendor_column_name_still_binds() -> None:
    """Header cells arrive as vendors wrote them: spaces, hyphens, the occasional
    quote. The checker quotes identifiers so those columns are referenceable."""
    result = duckdb_util.check_expression('"paid amt"', ["claim_id", "paid amt"])

    assert result.ok


def test_the_error_keeps_duckdbs_suggestion() -> None:
    """The Studio prints this under the input, so it should carry the answer and not
    just the complaint — a mistyped column is fixed by the candidate binding, and the
    `_src` alias the checker wraps the sample in is not a name anyone can type."""
    result = duckdb_util.check_expression("membr_id", COLUMNS)

    assert not result.ok
    assert "Candidate bindings" in result.error
    assert "member_id" in result.error
    assert "_src." not in result.error
    # The LINE/caret block points into the generated PREPARE, not into what was typed.
    assert "LINE 1" not in result.error


def test_an_unknown_function_keeps_its_did_you_mean() -> None:
    result = duckdb_util.check_expression("NO_SUCH_FUNCTION(dob_raw)", COLUMNS)

    assert not result.ok
    assert "Did you mean" in result.error
