"""IMPORT — read the source file into DuckDB using the schema's own metadata.

Everything lands as VARCHAR. That is not laziness: §3.9 has the mapping expressions do
the casting, so a column DuckDB would sniff as DOUBLE stays text until an expression
says otherwise. It also means IMPORT fails on file-shaped problems (delimiter, encoding,
column count) and never on value-shaped ones, which is what makes the error classes
worth acting on.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..models.enums import ErrorClass, FileFormat
from .duckdb_util import _ident, _literal
from .errors import StepError, first_line

#: The table every later step reads. One name, because the steps are a pipeline and
#: naming each stage's output after the stage that made it is how you end up with
#: `mapped_2_final`.
SOURCE_TABLE = "src"


def _csv_sql(path: Path, schema: dict[str, Any]) -> str:
    """read_csv with every option pinned. `auto_detect` stays off on purpose: the
    committed schema is the answer to what this file looks like, and letting DuckDB
    re-sniff would silently paper over exactly the mismatch we want reported.

    Which means `columns` is mandatory — DuckDB refuses auto_detect=false without it —
    and the schema's own field list supplies it, header or no header. That is the
    stronger behaviour in both directions: a headerless file gets names at all, and a
    file *with* a header can no longer smuggle in renamed columns that the mapping
    expressions have never heard of. If the file's column count disagrees with the
    list, that surfaces here as a column-count error, which is a fixable issue rather
    than a mapping that mysteriously returns NULL.
    """
    fields = sorted(schema.get("fields") or [], key=lambda f: f["ord"])
    options = [
        f"delim={_literal(schema['delimiter'] or ',')}",
        f"header={'true' if schema['has_header'] else 'false'}",
        f"skip={int(schema['skip_rows'] or 0)}",
        "ignore_errors=false",
    ]
    if fields:
        options += ["auto_detect=false", f"columns={_columns_struct(fields)}"]
    else:
        # No field list to impose (a schema drafted before its columns were read).
        # Sniffing is the only option left, and saying so beats failing to open it.
        options += ["auto_detect=true", "all_varchar=true"]
    if schema.get("quote_char"):
        options.append(f"quote={_literal(schema['quote_char'])}")
    if schema.get("encoding") and schema["encoding"].lower() not in ("utf-8", "utf8"):
        options.append(f"encoding={_literal(schema['encoding'])}")
    return f"SELECT * FROM read_csv({_literal(str(path))}, {', '.join(options)})"


def _columns_struct(fields: list[dict[str, Any]]) -> str:
    """`{'claim_id': 'VARCHAR', ...}` in `ord` order — the only thing that ties column 3
    to `dob_raw`. Every type is VARCHAR by §3.9; the expressions do the casting."""
    pairs = ", ".join(f"{_literal(f['name'])}: 'VARCHAR'" for f in fields)
    return "{" + pairs + "}"


def _fixed_sql(path: Path, schema: dict[str, Any]) -> str:
    """Fixed-width: read whole lines, then slice. Cumulative width over `ord` gives the
    offsets (§3.9), so the field list *is* the parser."""
    fields = sorted(schema["fields"], key=lambda f: f["ord"])
    if not all(f["width"] for f in fields):
        raise StepError(
            "fixed-width schema has fields with no width, so rows cannot be split",
            error_class=ErrorClass.COLUMN_COUNT,
        )
    slices, offset = [], 1
    for field in fields:
        width = int(field["width"])
        slices.append(f"trim(substr(line, {offset}, {width})) AS {_ident(field['name'])}")
        offset += width
    # Whole lines, so: no delimiter and no quoting. Both have to be said explicitly —
    # `delim=''` alone still lets a record that opens with a `"` be read as a quoted
    # field and fail the line. This asked for `delim='\x00'` until it was tested, which
    # DuckDB counts as four characters and refuses outright ("The delimiter option
    # cannot exceed a size of 1 byte"), taking every fixed-width import down with it.
    source = (
        f"SELECT * FROM read_csv({_literal(str(path))}, delim='', quote='', "
        f"header=false, all_varchar=true, auto_detect=false, "
        f"columns={{'line': 'VARCHAR'}})"
    )
    return f"SELECT {', '.join(slices)} FROM ({source})"


def source_sql(path: Path, schema: dict[str, Any]) -> str:
    """The SELECT that reads `path` the way this schema says to read it.

    Public because IMPORT is not the only thing that has to read a file this way: the
    expression checker binds against the sample through `sample_sql` below. One reader
    for both is the only way the Studio's preview and the job's import can be made to
    agree about a file's shape — and about its column names, which is where they had
    already come apart.
    """
    file_format = FileFormat(schema["file_format"])
    if file_format is FileFormat.PARQUET:
        return f"SELECT * FROM read_parquet({_literal(str(path))})"
    if file_format is FileFormat.FIXED:
        return _fixed_sql(path, schema)
    return _csv_sql(path, schema)


def sample_sql(sample_path: Path, schema: dict[str, Any]) -> str:
    """`source_sql` pointed at the ~100-line head (§3.5) instead of the original.

    Exactly two things differ, both of them write_sample's doing: the head is written
    UTF-8 whatever the original was decoded from, and a parquet's head lands as a comma
    CSV with a header row. Everything else — delimiter, header, skip, quoting, widths,
    and above all the field list — stays the schema's, because those are the parts an
    expression is written against.
    """
    read_as = {**schema, "encoding": "utf-8"}
    if FileFormat(schema["file_format"]) is FileFormat.PARQUET:
        read_as |= {
            "file_format": FileFormat.CSV.value,
            "delimiter": ",",
            "has_header": True,
            "skip_rows": 0,
            "quote_char": '"',
        }
    return source_sql(sample_path, read_as)


def run(con: Any, path: Path, schema: dict[str, Any]) -> int:
    """Materialise the file as `src` and return the row count.

    A table, not a view: every later step reads it more than once, and a view would
    re-parse the file each time — which also means a mid-file encoding fault would
    surface during VALIDATE rather than here, where it can be named.
    """
    if not path.exists():
        raise StepError(f"input file no longer exists: {path}", error_class=ErrorClass.UNKNOWN)

    select = source_sql(path, schema)
    try:
        con.execute(f"CREATE OR REPLACE TABLE {SOURCE_TABLE} AS {select}")
    except Exception as exc:
        raise StepError(_readable(exc, schema), payload={"sql": select}) from exc

    return con.execute(f"SELECT COUNT(*) FROM {SOURCE_TABLE}").fetchone()[0]


def _readable(exc: Exception, schema: dict[str, Any]) -> str:
    """DuckDB's column-count complaint is the delimiter story in disguise: if the file
    parsed as one column when the schema expects several, the separator is wrong, and
    saying so is the difference between a fixable error and a puzzle."""
    text = first_line(exc)
    expected = schema.get("ncols")
    if expected and expected > 1 and "column" in text.lower():
        delimiter = (schema["delimiter"] or ",").replace("\t", "\\t")
        return f"{text} (schema reads this file with delimiter {delimiter!r})"
    return text
