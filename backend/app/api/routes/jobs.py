"""/jobs — create, list, detail, resume, rerun (§4).

A run happens on a worker thread, not in the request: POST returns as soon as the row
exists, and the client watches the timeline fill. A 12,000-row file is a second of
DuckDB, but the endpoint should not be the thing that decides how big a file may be.

Pause, scheduling and apply-fix are not here yet — they belong with the agent loop and
the scheduler, and inventing half of each now would only have to be undone.
"""

from __future__ import annotations

import csv
import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from ...core import config
from ...etl import engine
from ...models.jobs import JobCreate, JobMappingFix, JobOut, JobSampleOut
from ...services import job_service, overrides
from .auth import current_user

router = APIRouter(prefix="/jobs", tags=["jobs"])


def _start(job_id: int) -> None:
    """Run one job in the background.

    A plain daemon thread: the work is a single DuckDB pipeline holding no request
    state, and every write it makes goes through the same short transactions the API
    uses. A task queue would be the right answer for many concurrent runs and the wrong
    amount of machinery for a demo that runs them one at a time.
    """
    threading.Thread(target=engine.run, args=(job_id,), daemon=True).start()


@router.get("", response_model=list[JobOut])
def list_jobs(
    limit: int = Query(default=50, ge=1, le=200),
    _user: dict[str, Any] = Depends(current_user),
) -> list[JobOut]:
    return [JobOut.from_row(row) for row in job_service.recent(limit)]


@router.post("", response_model=JobOut, status_code=status.HTTP_201_CREATED)
def create_job(body: JobCreate, user: dict[str, Any] = Depends(current_user)) -> JobOut:
    """Queue a run and start it.

    `input_schema_id` may be omitted when the file already carries a match — that is the
    common case from the Jobs page, where the whole point is that the matcher already
    decided which schema reads this file.
    """
    schema_id = body.input_schema_id
    if schema_id is None:
        if body.inbox_file_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="a job needs an input_schema_id, or an inbox_file_id that has one",
            )
        from ...services import intake

        row = intake.get(body.inbox_file_id)
        if row is None or row["input_schema_id"] is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="that file has not been matched to a schema yet",
            )
        schema_id = row["input_schema_id"]

    try:
        job = job_service.create(
            schema_id,
            input_path=body.input_path,
            inbox_file_id=body.inbox_file_id,
            user=user,
        )
    except job_service.JobError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    _start(job["id"])
    return JobOut.from_row(job)


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: int, _user: dict[str, Any] = Depends(current_user)) -> JobOut:
    """Job plus its whole timeline. This is what the detail view polls while a run is
    in flight, so the live view and the reload view are one code path (§3.12)."""
    try:
        row, events = job_service.with_events(job_id)
    except job_service.JobError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return JobOut.from_row(row, events)


@router.get("/{job_id}/sample", response_model=JobSampleOut)
def get_sample(job_id: int, _user: dict[str, Any] = Depends(current_user)) -> JobSampleOut:
    """Return the CSV preview generated beside a completed parquet output."""
    try:
        job = job_service.get(job_id)
    except job_service.JobError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if job["status"] != "finished":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="the job has not exported a sample yet",
        )

    # A job's output path is written by the service. Still verify it on every read so a
    # damaged database row cannot turn this endpoint into an arbitrary-file reader.
    runs_dir = config.RUNS_DIR.resolve()
    sample = (Path(job["output_dir"]) / "sample.csv").resolve()
    if not sample.is_relative_to(runs_dir) or not sample.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="the generated sample is unavailable")
    try:
        with sample.open(encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            headers = next(reader, [])
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="the generated sample cannot be read",
        ) from exc
    return JobSampleOut(headers=headers, rows=rows)


@router.post("/{job_id}/mapping-fix", response_model=JobOut)
def apply_mapping_fix(
    job_id: int, body: JobMappingFix, user: dict[str, Any] = Depends(current_user)
) -> JobOut:
    """Save a validated mapping repair for this job, ready for an explicit resume."""
    try:
        overrides.apply_mapping_fix(
            job_id, body.field_name, body.expression_sql, user=user
        )
        row, events = job_service.with_events(job_id)
    except overrides.OverrideError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return JobOut.from_row(row, events)


@router.delete(
    "/{job_id}/output",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    response_model=None,
)
def purge_job_output(job_id: int, user: dict[str, Any] = Depends(current_user)) -> None:
    """Purge generated files while retaining the run and audit trail."""
    try:
        job_service.purge_output(job_id, user=user)
    except job_service.JobError as exc:
        message = str(exc)
        code = status.HTTP_404_NOT_FOUND if message.endswith("does not exist") else status.HTTP_409_CONFLICT
        raise HTTPException(status_code=code, detail=message) from exc


@router.post("/{job_id}/resume", response_model=JobOut)
def resume_job(job_id: int, user: dict[str, Any] = Depends(current_user)) -> JobOut:
    """Continue an interrupted job from the step that failed.

    Not a rerun: the imported rows are still in this job's `work.duckdb`, so a fix to a
    mapping costs one re-map rather than a fresh read of the file.
    """
    try:
        job = job_service.get(job_id)
    except job_service.JobError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if not job_service.resumable(job):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"a {job['status']} job cannot be resumed — rerun it instead",
        )

    _start(job_id)
    return JobOut.from_row(job_service.get(job_id))


@router.post("/{job_id}/rerun", response_model=JobOut, status_code=status.HTTP_201_CREATED)
def rerun_job(job_id: int, user: dict[str, Any] = Depends(current_user)) -> JobOut:
    """Run the same file again as a *child* job (§3.11). The child gets its own
    output_dir, so nothing already exported is written over and the lineage is
    walkable."""
    try:
        parent = job_service.get(job_id)
        child = job_service.create(
            parent["input_schema_id"],
            input_path=parent["input_path"],
            inbox_file_id=parent["inbox_file_id"],
            parent_job_id=job_id,
            user=user,
        )
    except job_service.JobError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    _start(child["id"])
    return JobOut.from_row(child)
