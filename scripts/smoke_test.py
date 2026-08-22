"""Run the shortest real file-to-Parquet path against the seeded demo schema."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from backend.app.core import config  # noqa: E402
from backend.app.etl import engine  # noqa: E402
from backend.app.services import job_service, schema_service  # noqa: E402


def main() -> None:
    config.ensure_dirs()
    schemas = schema_service.list_inputs(status="committed", vendor="acme")
    if not schemas:
        raise SystemExit("no committed acme schema; run make setup")

    source = REPO_ROOT / "fixtures" / "demo" / "acme_claims_0822.csv"
    if not source.is_file():
        raise SystemExit(f"missing demo fixture: {source}")

    job = job_service.create(schemas[0]["id"], input_path=str(source))
    result = engine.run(job["id"])
    output = Path(result["output_dir"]) / "output.parquet"

    expected = ("finished", 320, 320, 320)
    actual = (
        result["status"],
        result["rows_in"],
        result["rows_kept"],
        result["rows_out"],
    )
    if actual != expected:
        raise SystemExit(f"unexpected job result: expected {expected}, got {actual}")
    if not output.is_file():
        raise SystemExit(f"missing output parquet: {output}")

    print(f"PASS job={result['id']} rows=320 output={output}")


if __name__ == "__main__":
    main()
