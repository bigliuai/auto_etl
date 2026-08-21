"""The deterministic sniff (§3.5): delimiter, header, width, encoding."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services import fingerprint


def test_comma_delimited_with_header(tmp_path: Path) -> None:
    p = tmp_path / "a.csv"
    p.write_text("id,name,dob\n1,Ann,1990-01-01\n2,Bo,1985-03-14\n")

    fp = fingerprint.sniff(p)

    assert fp["delimiter"] == ","
    assert fp["ncols"] == 3
    assert fp["has_header"] is True
    assert fp["encoding"] == "utf-8"
    assert fingerprint.structure_fingerprint(fp).startswith("hdr:")


def test_tab_beats_comma_when_both_are_consistent(tmp_path: Path) -> None:
    """A tab-separated file whose values also contain commas. The demo's sabotaged
    file is exactly this shape — metadata says one thing, the bytes say another."""
    p = tmp_path / "b.txt"
    p.write_text("id\tname\tnote\n1\tAnn\ta,b\n2\tBo\tc,d\n")

    fp = fingerprint.sniff(p)

    assert fp["delimiter"] == "\t"
    assert fp["ncols"] == 3


def test_header_hash_ignores_column_order_and_case(tmp_path: Path) -> None:
    """§3.5 normalizes to a lowercased, sorted set: a vendor reordering or recasing
    columns is the same schema, not a new lineage."""
    a = tmp_path / "a.csv"
    b = tmp_path / "b.csv"
    a.write_text("id,name,dob\n1,Ann,1990-01-01\n")
    b.write_text("DOB,Id,NAME\n1990-01-01,1,Ann\n")

    assert fingerprint.sniff(a)["header_hash"] == fingerprint.sniff(b)["header_hash"]


def test_header_hash_changes_when_columns_change(tmp_path: Path) -> None:
    a = tmp_path / "a.csv"
    b = tmp_path / "b.csv"
    a.write_text("id,name,dob\n1,Ann,1990-01-01\n")
    b.write_text("id,name,dob,paid\n1,Ann,1990-01-01,10\n")

    assert fingerprint.sniff(a)["header_hash"] != fingerprint.sniff(b)["header_hash"]


def test_fixed_width(tmp_path: Path) -> None:
    p = tmp_path / "c.dat"
    p.write_text(
        "0001Ann       19900101\n"
        "0002Bo        19850314\n"
        "0003Cy        19770902\n"
    )

    fp = fingerprint.sniff(p)

    assert fp["delimiter"] is None
    assert fp["row_width"] == 22
    assert fingerprint.structure_fingerprint(fp) == "fw:22"


def test_numeric_first_row_is_data_not_a_header(tmp_path: Path) -> None:
    p = tmp_path / "d.csv"
    p.write_text("1,Ann,1990-01-01\n2,Bo,1985-03-14\n")

    fp = fingerprint.sniff(p)

    assert fp["has_header"] is False
    assert fp["header_hash"] is None
    # No header and no fixed width means no structural factor, so §4 sends it to
    # triage rather than matching on filename alone.
    assert fingerprint.structure_fingerprint(fp) is None


def test_latin1_falls_back_rather_than_failing(tmp_path: Path) -> None:
    """The realistic legacy-vendor encoding (§3.8). It must sniff, not raise."""
    p = tmp_path / "e.csv"
    p.write_bytes("id,name\n1,Bj\xf6rn\n".encode("latin-1"))

    fp = fingerprint.sniff(p)

    assert fp["encoding"] == "latin-1"
    assert fp["ncols"] == 2


def test_empty_file_is_unreadable(tmp_path: Path) -> None:
    p = tmp_path / "empty.csv"
    p.write_text("   \n")

    with pytest.raises(fingerprint.UnreadableFile):
        fingerprint.sniff(p)


def test_a_quoted_field_containing_the_delimiter(tmp_path: Path) -> None:
    """`SMITH, ANN` inside a quoted cell is ordinary vendor data, not an edge case.
    Counting delimiters per line sees 2 in the header and 3 in the row and concludes
    the file is not delimited at all — which is why the sniff parses instead."""
    p = tmp_path / "a.csv"
    p.write_text('id,name,note\n1,Ann,"a,b"\n2,Bo,plain\n')

    fp = fingerprint.sniff(p)

    assert fp["delimiter"] == ","
    assert fp["ncols"] == 3


def test_a_quoted_header_cell_is_one_column(tmp_path: Path) -> None:
    p = tmp_path / "b.csv"
    p.write_text('id,"last, first",amt\n1,"Smith, Ann",10\n')

    fp = fingerprint.sniff(p)

    assert fp["ncols"] == 3
    # The quoted name stays one column, so the header hash reflects 3 fields, not 4.
    assert fp["header_hash"] == fingerprint._header_hash(
        ["id", "last, first", "amt"], layout="delim:,"
    )


def test_a_comma_inside_prose_is_not_a_delimiter(tmp_path: Path) -> None:
    """The negative case the consistency rule exists for: erratic commas in free text."""
    p = tmp_path / "c.txt"
    p.write_text(
        "the quick, brown fox\n"
        "jumps over the lazy dog\n"
        "one, two, three, four\n"
    )

    fp = fingerprint.sniff(p)

    assert fp["delimiter"] is None
    assert fp["ncols"] == 1


# ---------------------------------------------------------------- parquet


def _write_parquet(path: Path, select: str) -> Path:
    """A real parquet file, written the way any vendor tool would write one."""
    import duckdb

    con = duckdb.connect(":memory:")
    try:
        con.execute(f"COPY ({select}) TO '{path}' (FORMAT PARQUET)")
    finally:
        con.close()
    return path


def test_parquet_reads_its_own_schema(tmp_path: Path) -> None:
    """Nothing is guessed: the format carries its column names, so there is no
    delimiter, no encoding, and the header is true by construction (§3.5)."""
    p = _write_parquet(
        tmp_path / "globex_claims.parquet",
        "SELECT 'G100' AS claim_id, 'X900' AS member_id, DATE '1988-04-02' AS dob, "
        "75.40 AS paid_amt, 'PAID' AS status_cd",
    )

    fp = fingerprint.sniff(p)

    assert fp["ext"] == "parquet"
    assert fp["ncols"] == 5
    assert fp["has_header"] is True
    assert fp["delimiter"] is None
    assert fp["encoding"] is None
    assert fingerprint.structure_fingerprint(fp).startswith("hdr:")


def test_parquet_and_csv_of_the_same_feed_are_separate_structures(tmp_path: Path) -> None:
    """Same columns, two ways of reading them, so two structures — and two lineages.

    This used to assert the opposite: that a feed arriving as parquet instead of text
    was the same lineage. That made the hash a statement about columns alone, and the
    consequence was that committing a schema for one format archived the schema for the
    other, even though neither can ever claim the other's files (the matcher's format
    factor sees to that). A vendor sending both, or migrating gradually, needs both
    schemas live.

    Regression still guarded: `parquet_schema()` also returns the writer-named root node
    ('duckdb_schema', 'spark_schema', ...), which counted as a sixth column and made the
    hash depend on which tool wrote the file. That is why the *columns* still have to
    agree — asserted here by hashing them under a common layout."""
    pq = _write_parquet(
        tmp_path / "feed.parquet",
        "SELECT 'C001' AS claim_id, 'M100' AS member_id, "
        "DATE '1990-01-01' AS dob, 120.50 AS paid_amt",
    )
    csv_path = tmp_path / "feed.csv"
    csv_path.write_text("claim_id,member_id,dob,paid_amt\nC001,M100,1990-01-01,120.50\n")

    assert fingerprint.sniff(pq)["header_hash"] != fingerprint.sniff(csv_path)["header_hash"]
    columns = ["claim_id", "member_id", "dob", "paid_amt"]
    assert fingerprint.sniff(pq)["header_hash"] == fingerprint._header_hash(
        columns, layout="parquet"
    )
    assert fingerprint.sniff(csv_path)["header_hash"] == fingerprint._header_hash(
        columns, layout="delim:,"
    )


def test_the_same_columns_under_two_delimiters_are_two_structures(tmp_path: Path) -> None:
    """The bug this rule exists for: a comma extract and a pipe extract with identical
    headers hashed the same, so they were one lineage — and committing a schema for the
    pipe feed archived the schema still claiming every incoming CSV."""
    comma = tmp_path / "claims.csv"
    comma.write_text("claim_id,member_id,dob,paid_amt\nC001,M100,1990-01-01,120.50\n")
    pipe = tmp_path / "claims.txt"
    pipe.write_text("claim_id|member_id|dob|paid_amt\nC001|M100|1990-01-01|120.50\n")

    assert fingerprint.sniff(comma)["delimiter"] == ","
    assert fingerprint.sniff(pipe)["delimiter"] == "|"
    assert fingerprint.structure_fingerprint(fingerprint.sniff(comma)) != \
        fingerprint.structure_fingerprint(fingerprint.sniff(pipe))


def test_parquet_nested_columns_count_once(tmp_path: Path) -> None:
    """A struct is one column, not one per leaf — the physical tree also carries the
    list/element wrapper nodes, and none of those are things a mapping can select."""
    p = _write_parquet(
        tmp_path / "nested.parquet",
        "SELECT 'G1' AS claim_id, {'a': 1, 'b': 2} AS payload, [1, 2] AS tags",
    )

    fp = fingerprint.sniff(p)

    assert fp["ncols"] == 3
    assert fp["header_hash"] == fingerprint._header_hash(
        ["claim_id", "payload", "tags"], layout="parquet"
    )


def test_a_file_that_is_not_really_parquet_is_unreadable(tmp_path: Path) -> None:
    """Extension lies happen. It is `rejected`, not a 500."""
    p = tmp_path / "fake.parquet"
    p.write_text("claim_id,member_id\nC001,M100\n")

    with pytest.raises(fingerprint.UnreadableFile):
        fingerprint.sniff(p)


def test_the_sample_of_a_parquet_is_readable_csv(tmp_path: Path, data_dir: Path) -> None:
    """§5 only lets the agent read data/samples, and it reads text — so the binary
    original is landed there as CSV rather than copied."""
    p = _write_parquet(
        tmp_path / "globex.parquet",
        "SELECT 'G100' AS claim_id, 'PAID' AS status_cd "
        "UNION ALL SELECT 'G101', 'VOID'",
    )

    out = fingerprint.write_sample(7, p, fingerprint.sniff(p))

    assert out.suffix == ".csv"
    lines = out.read_text().splitlines()
    assert lines[0] == "claim_id,status_cd"
    assert len(lines) == 3


def test_one_composer_describes_a_file_everywhere(tmp_path: Path) -> None:
    """`describe` is what the feed card, the inbox row and the picker toast all print.

    It was written four times — once here and three times in the SPA — and the copies
    had drifted: the same fixed-width file read as 'chars/row' on two screens and
    'characters' on a third. The wording lives in one function now, so there is nowhere
    for a second one to disagree from.
    """
    pipes = tmp_path / "acme.psv"
    pipes.write_text("claim_id|member_id|dob\nC1|M1|1978-11-30\n")
    assert fingerprint.describe(fingerprint.sniff(pipes)) == "pipe-delimited, 3 cols"

    fixed = tmp_path / "legacy.dat"
    fixed.write_text("".join(f"{'x' * 40}\n" for _ in range(4)))
    assert fingerprint.describe(fingerprint.sniff(fixed)) == "fixed-width, 40 chars/row"


def test_a_latin_1_file_says_so(tmp_path: Path) -> None:
    """The sniffed encoding is only ever visible here, and a latin-1 extract is the one
    that surfaces an encoding error three steps into a run."""
    p = tmp_path / "legacy.csv"
    p.write_bytes("name,city\nJos\xe9,M\xe1laga\n".encode("latin-1"))

    assert fingerprint.describe(fingerprint.sniff(p)) == "comma-delimited, 2 cols · latin-1"
