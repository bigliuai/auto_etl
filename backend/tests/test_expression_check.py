"""DuckDB expression checking (§3.10, §4) — the call behind syntax_ok and /mappings/check."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.etl import duckdb_util

NAMES = ("claim_id", "member_id", "dob_raw", "paid_amt")


def schema(*names: str, **read: Any) -> dict[str, Any]:
    """An input schema in the shape the ETL reads a file with: parse settings plus the
    field list, as `run_context` and `schema_service._read_as` build it.

    The checker takes this rather than a list of column names because the names alone
    do not say how to get them out of a file — which is exactly how a preview came to
    be read with the vendor's header instead of the schema's field list.
    """
    base = {
        "file_format": "csv",
        "delimiter": ",",
        "quote_char": '"',
        "has_header": True,
        "skip_rows": 0,
        "encoding": "utf-8",
        "row_width": None,
        "ncols": len(names),
        "fields": [
            {"ord": i, "name": n, "width": None} for i, n in enumerate(names, start=1)
        ],
    }
    return {**base, **read}


SCHEMA = schema(*NAMES)


def test_a_valid_expression_binds() -> None:
    result = duckdb_util.check_expression("UPPER(member_id)", SCHEMA)

    assert result.ok
    assert result.error is None


def test_an_unknown_column_is_caught_before_the_job_runs() -> None:
    """The whole point of checking at edit time: this would otherwise surface as a
    failed import in the middle of a demo."""
    result = duckdb_util.check_expression("UPPER(membr_id)", SCHEMA)

    assert not result.ok
    assert "membr_id" in result.error


def test_an_unknown_function_is_caught() -> None:
    result = duckdb_util.check_expression("NO_SUCH_FUNCTION(dob_raw)", SCHEMA)

    assert not result.ok


def test_a_constant_expression_is_legal() -> None:
    """§3.10 lists `'ACME'` as a valid mapping — a column the source does not carry
    but the master requires."""
    assert duckdb_util.check_expression("'ACME'", SCHEMA).ok


def test_a_statement_is_not_an_expression() -> None:
    """The engine wraps this as `<expr> AS <field>`, so a `;` would let one mapping
    smuggle a second statement into the generated SELECT."""
    result = duckdb_util.check_expression("member_id; DROP TABLE mappings", SCHEMA)

    assert not result.ok
    assert ";" in result.error


def test_an_empty_expression_is_not_ok() -> None:
    assert not duckdb_util.check_expression("   ", SCHEMA).ok


def test_columns_bind_as_varchar_whatever_they_look_like() -> None:
    """IMPORT reads everything as VARCHAR and lets the expression cast (§3.9), so the
    check has to bind them the same way or it would reject correct mappings."""
    assert duckdb_util.check_expression("TRY_CAST(paid_amt AS DECIMAL(12,2))", SCHEMA).ok
    assert duckdb_util.check_expression("strptime(dob_raw,'%m%d%Y')::DATE", SCHEMA).ok


def test_a_sample_turns_the_check_into_a_preview(tmp_path: Path) -> None:
    """"This parses" and "this produces 1985-03-14 from 03141985" are different
    questions, and the second is the one a human actually has (§2.2)."""
    sample = tmp_path / "1_head.csv"
    sample.write_text("member_id,dob_raw\nM100,03141985\n")

    result = duckdb_util.check_expression(
        "strptime(dob_raw,'%m%d%Y')::DATE", schema("member_id", "dob_raw"), sample_path=sample
    )

    assert result.ok
    assert result.preview == "1985-03-14"


def test_a_preview_that_fails_on_real_data_is_not_ok(tmp_path: Path) -> None:
    """Binding is not the same as working. This one compiles against any column set
    and still cannot parse the values in the file."""
    sample = tmp_path / "2_head.csv"
    sample.write_text("member_id,dob_raw\nM100,not-a-date\n")

    result = duckdb_util.check_expression(
        "strptime(dob_raw,'%m%d%Y')::DATE", schema("member_id", "dob_raw"), sample_path=sample
    )

    assert not result.ok


def test_a_precondition_is_checked_in_where_position() -> None:
    """§3.8 stores it as a bare WHERE expression (no WHERE keyword), so it is bound in
    WHERE position — `AND`/`OR` chains and IN-lists have to be legal there."""
    with_status = schema(*NAMES, "status_cd")

    assert duckdb_util.check_precondition("status_cd <> 'VOID'", with_status).ok
    assert duckdb_util.check_precondition("status_cd IN ('A','B')", with_status).ok
    assert not duckdb_util.check_precondition("status_cd <> ", with_status).ok


def test_a_numeric_comparison_needs_an_explicit_cast() -> None:
    """§3.9 has IMPORT read every column as VARCHAR and lets the expressions do the
    casting — so `paid_amt > 0`, which is the precondition §3.8 gives as its example,
    cannot bind here or at run time. DuckDB refuses VARCHAR vs INTEGER rather than
    guessing, and surfacing that at edit time is the entire reason this check exists."""
    assert not duckdb_util.check_precondition("paid_amt > 0", SCHEMA).ok
    assert duckdb_util.check_precondition(
        "TRY_CAST(paid_amt AS DECIMAL(12,2)) > 0", SCHEMA
    ).ok


def test_a_quoted_vendor_column_name_still_binds() -> None:
    """Header cells arrive as vendors wrote them: spaces, hyphens, the occasional
    quote. The checker quotes identifiers so those columns are referenceable."""
    result = duckdb_util.check_expression('"paid amt"', schema("claim_id", "paid amt"))

    assert result.ok


def test_the_error_keeps_duckdbs_suggestion() -> None:
    """The Studio prints this under the input, so it should carry the answer and not
    just the complaint — a mistyped column is fixed by the candidate binding, and the
    `_src` alias the checker wraps the sample in is not a name anyone can type."""
    result = duckdb_util.check_expression("membr_id", SCHEMA)

    assert not result.ok
    assert "Candidate bindings" in result.error
    assert "member_id" in result.error
    assert "_src." not in result.error
    # The LINE/caret block points into the generated PREPARE, not into what was typed.
    assert "LINE 1" not in result.error


def test_an_unknown_function_keeps_its_did_you_mean() -> None:
    result = duckdb_util.check_expression("NO_SUCH_FUNCTION(dob_raw)", SCHEMA)

    assert not result.ok
    assert "Did you mean" in result.error


def test_a_precondition_binds_against_the_same_names(tmp_path: Path) -> None:
    """The same mismatch cost more here than a red badge in the grid: `update_input`
    refuses a precondition that does not compile, so a vendor header turned saving one
    into a 400 with a binder error in the body."""
    sample = tmp_path / "8_head.csv"
    sample.write_text("Member Nbr,Claim Number\nM100,C-77\n")

    result = duckdb_util.check_precondition(
        "member_nbr <> ''", schema("member_nbr", "claim_number"), sample_path=sample
    )

    assert result.ok, result.error


def test_a_vendor_header_binds_by_the_schemas_field_names(tmp_path: Path) -> None:
    """The regression this reading was built for. §3.9 sanitises `Member Nbr` into the
    legal identifier `member_nbr` when the schema is drafted, and every expression is
    written against that — but the sample's header row still says `Member Nbr`. Letting
    the file name its own columns bound the expression to a different table:

        Binder Error: Referenced column "member_nbr" not found in FROM clause!
        Candidate bindings: "Member Nbr", "Claim Number"

    which `set_mapping` cached as `syntax_ok = 0`, marking correct SQL broken for every
    vendor whose header is not already an identifier — which is most of them.
    """
    sample = tmp_path / "3_head.csv"
    sample.write_text("Member Nbr,Claim Number\nM100,C-77\n")

    result = duckdb_util.check_expression(
        "UPPER(member_nbr)", schema("member_nbr", "claim_number"), sample_path=sample
    )

    assert result.ok, result.error
    assert result.preview == "M100"


def test_the_sample_is_read_with_the_schemas_delimiter(tmp_path: Path) -> None:
    """write_sample keeps the original's separator, and the schema is the record of
    what it is. Sniffing it again is a second opinion about a settled question, and it
    is wrong exactly where it matters — a pipe feed whose values contain commas."""
    sample = tmp_path / "4_head.psv"
    sample.write_text("member_nbr|full_name\nM100|Smith, John\n")

    result = duckdb_util.check_expression(
        "full_name",
        schema("member_nbr", "full_name", delimiter="|"),
        sample_path=sample,
    )

    assert result.ok, result.error
    assert result.preview == "Smith, John"


def test_a_headerless_sample_keeps_its_first_row(tmp_path: Path) -> None:
    """`header=true` regardless of the schema fed row 1 to DuckDB as column names, so a
    headerless file previewed row 2 and named its columns after its own first record."""
    sample = tmp_path / "5_head.csv"
    sample.write_text("M100,C-77\nM101,C-78\n")

    result = duckdb_util.check_expression(
        "col_01",
        schema("col_01", "col_02", has_header=False),
        sample_path=sample,
    )

    assert result.ok, result.error
    assert result.preview == "M100"


def test_a_fixed_width_sample_is_sliced_by_the_field_widths(tmp_path: Path) -> None:
    """A fixed-width sample has no delimiter to find at all — its field list *is* the
    parser (§3.9), the same one IMPORT slices rows with."""
    sample = tmp_path / "6_head.txt"
    sample.write_text("M100      C-77      \n")
    fixed = schema(
        "member_nbr", "claim_number",
        file_format="fixed", delimiter=None, has_header=False, row_width=20,
    )
    for field, width in zip(fixed["fields"], (10, 10)):
        field["width"] = width

    result = duckdb_util.check_expression("claim_number", fixed, sample_path=sample)

    assert result.ok, result.error
    assert result.preview == "C-77"


def test_a_parquet_schema_reads_the_csv_head_write_sample_landed(tmp_path: Path) -> None:
    """§3.5 writes a parquet's head as CSV, so reading the sample as CSV while the
    schema says parquet is the one difference between the sample and the original that
    is allowed to exist. The column names still come from the field list — a parquet's
    own column names go through the same sanitising as a header row's."""
    sample = tmp_path / "7_head.csv"
    sample.write_text("Member Nbr,Claim Number\nM100,C-77\n")

    result = duckdb_util.check_expression(
        "UPPER(member_nbr)",
        schema("member_nbr", "claim_number", file_format="parquet", delimiter=None),
        sample_path=sample,
    )

    assert result.ok, result.error
    assert result.preview == "M100"


def test_a_sample_the_schema_cannot_read_still_gets_a_verdict(tmp_path: Path) -> None:
    """A delimiter edited to the wrong character leaves the sample unreadable as this
    schema. That is the file's problem, not the expression's, and reporting it as the
    expression's would cache `syntax_ok = 0` for SQL with nothing wrong with it — so
    the check falls back to binding against the names, which it can still answer."""
    sample = tmp_path / "9_head.psv"
    sample.write_text("member_nbr|full_name\nM100|Smith, John\n")
    wrong = schema("member_nbr", "full_name", delimiter=";")

    result = duckdb_util.check_expression("UPPER(member_nbr)", wrong, sample_path=sample)
    assert result.ok, result.error
    assert result.preview is None                # no row to show, only a verdict
    # And the fallback is a real check, not a shrug: a typo is still a typo.
    assert not duckdb_util.check_expression("UPPER(membr_nbr)", wrong, sample_path=sample).ok


def test_a_fixed_width_draft_without_widths_still_checks(tmp_path: Path) -> None:
    """§3.9 leaves a fixed-width file's field map to a human or the agent, so the draft
    spends a while with names and no widths. Nothing can slice the sample into columns
    yet; the names are still worth checking an expression against."""
    sample = tmp_path / "10_head.txt"
    sample.write_text("M100      C-77      \n")
    draft = schema(
        "member_nbr", "claim_number",
        file_format="fixed", delimiter=None, has_header=False, row_width=20,
    )

    assert duckdb_util.check_expression("UPPER(member_nbr)", draft, sample_path=sample).ok
    assert not duckdb_util.check_expression("UPPER(membr_nbr)", draft, sample_path=sample).ok
