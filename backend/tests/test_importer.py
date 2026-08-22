"""IMPORT reading a file the way its schema says to (§3.9).

Whole-file behaviour, not the engine's: `importer.run` against a real file and a real
DuckDB connection, because what these cover is the SQL the reader generates rather than
the state machine that calls it.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from app.etl import importer


def _schema(*fields: tuple[str, int | None], **read: object) -> dict:
    base = {
        "file_format": "csv",
        "delimiter": ",",
        "quote_char": '"',
        "has_header": True,
        "skip_rows": 0,
        "encoding": "utf-8",
        "row_width": None,
        "ncols": len(fields),
        "fields": [
            {"ord": i, "name": name, "width": width}
            for i, (name, width) in enumerate(fields, start=1)
        ],
    }
    return {**base, **read}


def test_a_fixed_width_file_is_sliced_into_its_fields(tmp_path: Path) -> None:
    """The field list is the parser (§3.9), which means read_csv has to hand it whole
    lines first — no separator and no quoting.

    Asking for `delim='\\x00'` looked like a byte that could never appear in one and was
    in fact the four characters backslash-x-0-0, which DuckDB refuses outright: "The
    delimiter option cannot exceed a size of 1 byte". Every fixed-width import failed
    on its first row, which nothing here noticed because nothing here read one.
    """
    path = tmp_path / "acme_claims_0817.txt"
    path.write_text("M100      C-77      \nM101      C-78      \n", encoding="utf-8")
    schema = _schema(
        ("member_nbr", 10), ("claim_number", 10),
        file_format="fixed", delimiter=None, has_header=False, row_width=20,
    )

    con = duckdb.connect(":memory:")
    try:
        rows = importer.run(con, path, schema)
        table = con.execute(f"SELECT * FROM {importer.SOURCE_TABLE} ORDER BY member_nbr").fetchall()
    finally:
        con.close()

    assert rows == 2
    assert table == [("M100", "C-77"), ("M101", "C-78")]


def test_a_fixed_width_record_may_begin_with_a_quote(tmp_path: Path) -> None:
    """A `"` in column 1 is a value in a fixed-width file, never an opening quote. With
    DuckDB's default quoting it read on to end-of-file looking for the partner."""
    path = tmp_path / "acme_claims_0818.txt"
    path.write_text('"M100     C-77      \nM101      C-78      \n', encoding="utf-8")
    schema = _schema(
        ("member_nbr", 10), ("claim_number", 10),
        file_format="fixed", delimiter=None, has_header=False, row_width=20,
    )

    con = duckdb.connect(":memory:")
    try:
        assert importer.run(con, path, schema) == 2
        first = con.execute(
            f"SELECT member_nbr FROM {importer.SOURCE_TABLE} LIMIT 1"
        ).fetchone()[0]
    finally:
        con.close()

    assert first == '"M100'


def test_the_header_a_vendor_wrote_does_not_name_the_columns(tmp_path: Path) -> None:
    """§3.9's names are the schema's, not the file's: `Member Nbr` is stored as
    `member_nbr` because expressions reference it directly, and IMPORT imposes that
    list on the file rather than reading names back out of the header row."""
    path = tmp_path / "acme_claims_0819.csv"
    path.write_text("Member Nbr,Claim Number\nM100,C-77\n", encoding="utf-8")
    schema = _schema(("member_nbr", None), ("claim_number", None))

    con = duckdb.connect(":memory:")
    try:
        assert importer.run(con, path, schema) == 1
        columns = [
            r[0] for r in con.execute(f"DESCRIBE {importer.SOURCE_TABLE}").fetchall()
        ]
    finally:
        con.close()

    assert columns == ["member_nbr", "claim_number"]
