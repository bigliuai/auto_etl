"""Fingerprinting — extension, delimiter/width sniff, header hash, encoding, ncols.
Writes fingerprint_json and the agent-readable head into data/samples (§3.5).

Deterministic and cheap: everything below reads the first 64 KB and nothing else, so
adding a folder of large files costs a few hundred KB of I/O rather than a full parse.
No LLM is involved — this is the half of the two-factor match (§3.8) that has to be
reproducible, because a match that changes its mind between runs is not a match.

The output dict is exactly §3.5's eight keys. The matcher's `structure_fingerprint`
('hdr:a13f8c2e' / 'fw:318') is derived from it by `structure_fingerprint()` rather than
stored twice, so the two can never disagree.
"""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any

from ..core import config

# Enough for ~100 lines of a typical vendor extract without reading a 2 GB file.
SNIFF_BYTES = 64 * 1024
SAMPLE_LINES = 100

# Ordered by how strongly each one implies "this is the delimiter" when it fits. A file
# using ';' as a decimal-adjacent separator is rarer than one using ',' as a field one.
DELIMITER_CANDIDATES = ("\t", "|", ",", ";")

# Below this, equal-length lines are a coincidence (three 4-char lines), not a fixed
# -width record layout.
MIN_FIXED_WIDTH = 20
MIN_FIXED_LINES = 3


class UnreadableFile(Exception):
    """Empty, undecodable, or otherwise not a data file. Caller marks it `rejected`."""


def _decode(raw: bytes) -> tuple[str, str]:
    """Return (text, encoding). latin-1 is the realistic fallback for legacy extracts
    (§3.8) and it cannot fail, so this always terminates with an answer."""
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def _lines(text: str, complete_only: bool = True) -> list[str]:
    """Split into lines, dropping the last one if the read cut it mid-way — a truncated
    final line would corrupt both the delimiter count and the fixed-width test."""
    out = text.splitlines()
    if complete_only and out and not text.endswith(("\n", "\r")):
        out = out[:-1]
    return [ln for ln in out if ln.strip()]


def _detect_delimiter(lines: list[str]) -> tuple[str | None, int]:
    """Return (delimiter, field_count), or (None, 1) if nothing splits the file cleanly.

    A delimiter is the candidate that yields the same field count > 1 on every sampled
    line. Consistency is the signal: a comma inside prose splits erratically, a real
    separator does not.

    Parsed with csv.reader rather than str.count, because counting cannot see quoting.
    `1,Ann,"a,b"` holds three commas and `id,name,note` holds two, so a raw count calls
    a perfectly ordinary CSV inconsistent and gives up on it — and a quoted field
    containing the delimiter is the normal case in vendor data, not an edge case.
    """
    sample = lines[:20]
    best: tuple[str, int] | None = None
    for cand in DELIMITER_CANDIDATES:
        try:
            widths = {len(row) for row in csv.reader(sample, delimiter=cand)}
        except csv.Error:
            continue
        if len(widths) == 1:
            n = widths.pop()
            if n > 1 and (best is None or n > best[1]):
                best = (cand, n)
    return best if best else (None, 1)


def _looks_like_header(cells: list[str]) -> bool:
    """Row 1 is names, not data, when every cell is present, distinct, and not a number.
    Wrong sometimes — a file whose first data row happens to be all-text reads as a
    header — which is why §2.2 lets a human flip it before the schema is committed."""
    if not cells or any(not c.strip() for c in cells):
        return False
    if len({c.strip().lower() for c in cells}) != len(cells):
        return False
    for c in cells:
        try:
            float(c.strip())
            return False        # a numeric cell means this is data
        except ValueError:
            continue
    return True


def _header_hash(names: list[str], *, layout: str) -> str:
    """sha256 of the normalized (lowercased, sorted) column-name set, salted with how
    the file has to be read — §3.5.

    Sorted, so a vendor reordering columns without changing them stays the same schema.
    Lowercased, so a casing change does not mint a new lineage.

    `layout` — the delimiter, or the format when there is none — is folded in because
    the column names alone do not say how to get them back out of the file. A
    pipe-delimited extract and a comma one with identical headers are not the same
    structure: read either with the other's settings and you get one column of garbage.
    Leaving it out made them one lineage, so committing a schema for the second
    archived the schema for the first, and the matcher had no way to tell them apart.
    """
    normalized = ",".join(sorted(n.strip().lower() for n in names))
    return hashlib.sha256(f"{layout}\x1f{normalized}".encode("utf-8")).hexdigest()


def _sniff_parquet(path: Path) -> dict[str, Any]:
    """Parquet carries its own schema, so there is nothing to guess — read the column
    names and hash them the same way, and the two formats compare on equal terms."""
    import duckdb   # local: a ~50 ms import that the text path should not pay for

    con = duckdb.connect(":memory:")
    try:
        # DESCRIBE, not parquet_schema(): the latter returns the *physical* tree — the
        # writer-named root ('duckdb_schema', 'spark_schema', ...) plus a node per nested
        # leaf and list wrapper — so the same columns written by two tools would hash
        # differently. DESCRIBE returns the logical top-level columns, which is what a
        # CSV header row is.
        cols = [
            r[0]
            for r in con.execute(
                "DESCRIBE SELECT * FROM read_parquet(?)", [str(path)]
            ).fetchall()
        ]
    except Exception as exc:                       # not parquet, or corrupt
        raise UnreadableFile(f"could not read parquet schema: {exc}") from exc
    finally:
        con.close()

    if not cols:
        raise UnreadableFile("parquet file has no columns")

    return {
        "ext": "parquet",
        "delimiter": None,
        "ncols": len(cols),
        "has_header": True,       # always, by format
        "row_width": None,
        "encoding": None,         # binary
        "header_hash": _header_hash(cols, layout="parquet"),
        "first_row_len": None,
    }


def sniff(path: Path) -> dict[str, Any]:
    """The §3.5 fingerprint of one file. Raises UnreadableFile on anything unparseable."""
    ext = path.suffix.lstrip(".").lower()
    if ext == "parquet":
        return _sniff_parquet(path)

    raw = path.read_bytes()[:SNIFF_BYTES]
    if not raw.strip():
        raise UnreadableFile("file is empty")

    text, encoding = _decode(raw)
    lines = _lines(text, complete_only=len(raw) == SNIFF_BYTES)
    if not lines:
        raise UnreadableFile("file has no non-blank lines")

    delimiter, ncols = _detect_delimiter(lines)
    fp: dict[str, Any] = {
        "ext": ext,
        "delimiter": delimiter,
        "ncols": None,
        "has_header": False,
        "row_width": None,
        "encoding": encoding,
        "header_hash": None,
        "first_row_len": len(lines[0]),
    }

    if delimiter:
        # Re-parsed rather than str.split, so a quoted header cell keeps its delimiter
        # instead of being torn into two bogus column names.
        cells = next(csv.reader(lines[:1], delimiter=delimiter), [])
        fp["ncols"] = ncols
        fp["has_header"] = _looks_like_header(cells)
        if fp["has_header"]:
            fp["header_hash"] = _header_hash(cells, layout=f"delim:{delimiter}")
        return fp

    widths = {len(ln) for ln in lines[:20]}
    if len(lines) >= MIN_FIXED_LINES and len(widths) == 1:
        width = widths.pop()
        if width >= MIN_FIXED_WIDTH:
            fp["row_width"] = width      # fixed-width; ncols needs the field map (§3.9)
            return fp

    # No delimiter and no consistent width: a single-column file.
    fp["ncols"] = 1
    fp["has_header"] = _looks_like_header([lines[0]])
    if fp["has_header"]:
        fp["header_hash"] = _header_hash([lines[0]], layout="single")
    return fp


def structure_fingerprint(fp: dict[str, Any]) -> str | None:
    """The matcher's structural factor (§3.8): 'hdr:a13f8c2e' or 'fw:318'.

    The `hdr:` hash covers the delimiter as well as the column names, so two feeds that
    share a header row but not a separator are two structures, not one.

    None when a file has neither — a headerless delimited file is matchable by filename
    pattern alone, and §4 requires both factors to agree, so it will land in triage
    rather than silently matching on one."""
    if fp.get("header_hash"):
        return f"hdr:{fp['header_hash'][:8]}"
    if fp.get("row_width"):
        return f"fw:{fp['row_width']}"
    return None


#: How a separator is said out loud. Used only for the human-readable summary below —
#: the matcher compares raw delimiters, never these words.
_DELIMITER_NAMES = {"\t": "tab", "|": "pipe", ",": "comma", ";": "semicolon"}


def describe(fp: dict[str, Any]) -> str:
    """The half-sentence a feed card, an inbox row and the picker toast all show:
    'pipe-delimited, 42 cols' (§2.1).

    One composer, because there were four — one here and three in the SPA — and they
    had already drifted: the same file read as 'fixed-width, 318 chars/row' in two
    places and 'Fixed width · 318 characters' in a third, and only one of them
    mentioned a latin-1 fallback. It is derived rather than stored for the same reason
    `structure_fingerprint` is: it is a pure function of the fingerprint, and storing
    it would be a second thing to keep in step with a re-sniff.
    """
    if fp.get("ext") == "parquet":
        return f"parquet, {fp.get('ncols')} cols"
    if fp.get("row_width"):
        return f"fixed-width, {fp['row_width']} chars/row"
    if not fp.get("delimiter"):
        return "single column"

    name = _DELIMITER_NAMES.get(fp["delimiter"], "delimited")
    cols = f", {fp['ncols']} cols" if fp.get("ncols") else ""
    # Worth saying: a latin-1 file is the one that will surface an encoding error three
    # steps later, and this is the only place anyone sees the sniffed encoding.
    encoding = " · latin-1" if fp.get("encoding") == "latin-1" else ""
    return f"{name}-delimited{cols}{encoding}"


def file_format(fp: dict[str, Any]) -> str:
    """The §3.8 `file_format` this file is, derived rather than stored twice — same
    reasoning as `structure_fingerprint`.

    Since the three-factor match compares this against a committed schema's declared
    format, `csv` has to mean what §3.8 says it means: *any* delimited text. A .psv and
    a .txt are both csv here; only the binary and the un-delimited cases differ."""
    if fp.get("ext") == "parquet":
        return "parquet"
    if fp.get("row_width"):
        return "fixed"
    return "csv"


def write_sample(file_id: int, path: Path, fp: dict[str, Any]) -> Path:
    """Write the first ~100 lines into data/samples — the *only* input path §5's
    OpenShell policy grants the agent. Source files may live anywhere on the box; this
    copy is why that is safe."""
    config.SAMPLES_DIR.mkdir(parents=True, exist_ok=True)

    if fp["ext"] == "parquet":
        import duckdb

        out = config.SAMPLES_DIR / f"{file_id}_head.csv"
        con = duckdb.connect(":memory:")
        try:
            # COPY's target and LIMIT are parsed, not bound, so neither can be a `?`.
            # The source path is the only caller-controlled value here and it stays a
            # parameter; the target is ours, quote-doubled for the same reason.
            target = str(out).replace("'", "''")
            con.execute(
                f"COPY (SELECT * FROM read_parquet(?) LIMIT {SAMPLE_LINES}) "
                f"TO '{target}' (HEADER, FORMAT CSV)",
                [str(path)],
            )
        except Exception as exc:
            # A schema that reads but data pages that do not. Intake's contract is that
            # anything unparseable becomes `rejected`, never a 500.
            raise UnreadableFile(f"could not read parquet rows: {exc}") from exc
        finally:
            con.close()
        return out

    out = config.SAMPLES_DIR / f"{file_id}_head.{fp['ext'] or 'txt'}"
    raw = path.read_bytes()[:SNIFF_BYTES]
    text, _ = _decode(raw)
    head = _lines(text, complete_only=len(raw) == SNIFF_BYTES)[:SAMPLE_LINES]
    out.write_text("\n".join(head) + "\n", encoding="utf-8")
    return out
