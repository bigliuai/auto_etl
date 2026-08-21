"""EXPORT — parquet plus a 100-row CSV sample into data/runs/<job_id>/.

Two artefacts because they answer different questions: the parquet is the deliverable,
and the sample is what the UI can show without loading a columnar file in the browser.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .duckdb_util import _literal
from .errors import StepError
from .mapper import MAPPED_TABLE

SAMPLE_ROWS = 100
OUTPUT_NAME = "output.parquet"
SAMPLE_NAME = "sample.csv"


def run(con: Any, output_dir: Path) -> dict[str, Any]:
    """Write both files and return what the export event reports."""
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / OUTPUT_NAME
    sample = output_dir / SAMPLE_NAME
    try:
        con.execute(
            f"COPY (SELECT * FROM {MAPPED_TABLE}) TO {_literal(str(output))} (FORMAT PARQUET)"
        )
        con.execute(
            f"COPY (SELECT * FROM {MAPPED_TABLE} LIMIT {SAMPLE_ROWS}) "
            f"TO {_literal(str(sample))} (FORMAT CSV, HEADER)"
        )
    except Exception as exc:
        text = str(exc).strip()
        raise StepError(text.splitlines()[0] if text else exc.__class__.__name__) from exc

    rows = con.execute(f"SELECT COUNT(*) FROM {MAPPED_TABLE}").fetchone()[0]
    return {
        "rows_out": rows,
        "output_path": str(output),
        "sample_path": str(sample),
        "bytes": output.stat().st_size,
    }
