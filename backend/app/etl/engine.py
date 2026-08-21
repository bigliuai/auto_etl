"""The per-job state machine (§4):

  IMPORT -> PRECONDITION -> MAP -> VALIDATE -> EXPORT -> FINISHED
  any step error -> AgentOrchestrator.handle(issue) -> retry step | INTERRUPTED

Reads its effective config as committed-schema values overlaid with the job overrides
for this run. Resume re-enters at jobs.current_step, not from scratch.

The agent half is not wired yet, so today every error takes the second branch: the job
stops at INTERRUPTED with the failing step recorded, which is precisely the state a
`retry_budget` of 0 produces and the one the human-fix demo beat starts from. When
`fix_issue` lands it slots in at `_handle_failure` without moving anything else.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ..core import clock
from ..db import connection
from ..models.enums import EventActor, EventObjectType, EventVerb, JobEventKind, JobStatus, Step
from ..services import event_service, job_service
from . import errors, exporter, importer, mapper, precondition, validator

#: Step order is the pipeline. Resume slices this list from `current_step`, which is why
#: it is data rather than a chain of function calls.
STEPS: tuple[Step, ...] = (
    Step.IMPORT, Step.PRECONDITION, Step.MAP, Step.VALIDATE, Step.EXPORT,
)

WORK_DB = "work.duckdb"


def run(job_id: int) -> dict[str, Any]:
    """Execute one job to a terminal or interrupted state, and return the job row.

    Returns rather than raises on a step failure: a job that stopped is a normal,
    inspectable outcome with a timeline explaining it, not an exception for the caller
    to interpret. Only a broken *job* — a missing row, an uncommitted schema — raises.
    """
    context = job_service.run_context(job_id)
    job, schema, columns = context["job"], context["schema"], context["columns"]

    output_dir = Path(job["output_dir"])
    output_dir.mkdir(parents=True, exist_ok=True)

    started = job["started_at"] or clock.iso_now()
    job_service.update(job_id, status=JobStatus.RUNNING.value, started_at=started,
                       error_summary=None)

    import duckdb

    con = duckdb.connect(str(output_dir / WORK_DB))
    try:
        for step in _remaining(job):
            job_service.update(job_id, current_step=step.value, current_field=None)
            _emit(job_id, JobEventKind.STEP_START, step, _start_message(step, job, schema))
            try:
                summary = _STEP_RUNNERS[step](con, job_id, job, schema, columns, output_dir)
            except errors.StepError as exc:
                return _handle_failure(job_id, step, exc)
            except Exception as exc:                      # noqa: BLE001 — see below
                # Anything the steps did not anticipate still belongs on the timeline as
                # a classified issue rather than a traceback in a log nobody opens.
                return _handle_failure(job_id, step, errors.StepError(str(exc)))
            _emit(job_id, JobEventKind.STEP_OK, step, summary["message"],
                  payload=summary.get("payload"))
            if summary.get("columns"):
                job_service.update(job_id, **summary["columns"])
    finally:
        con.close()

    return _finish(job_id, job, schema)


# ------------------------------------------------------------------ the five steps


def _do_import(con, job_id, job, schema, columns, output_dir) -> dict[str, Any]:
    rows = importer.run(con, Path(job["input_path"]), schema)
    if rows == 0:
        raise errors.StepError("the file parsed but held no data rows")
    return {
        "message": f"Import OK — {rows:,} rows",
        "columns": {"rows_in": rows},
        "payload": {"rows_in": rows},
    }


def _do_precondition(con, job_id, job, schema, columns, output_dir) -> dict[str, Any]:
    kept = precondition.run(con, schema.get("precondition_sql"))
    total = job_service.get(job_id)["rows_in"] or kept
    dropped = total - kept
    message = (
        f"Precondition — {kept:,} rows retained"
        + (f" ({dropped:,} filtered out)" if dropped else " (nothing filtered)")
    )
    return {
        "message": message,
        "columns": {"rows_kept": kept},
        "payload": {"rows_kept": kept, "rows_dropped": dropped,
                    "precondition_sql": schema.get("precondition_sql")},
    }


def _do_map(con, job_id, job, schema, columns, output_dir) -> dict[str, Any]:
    rows = mapper.run(con, columns)
    mapped = sum(1 for c in columns if (c.get("expression_sql") or "").strip())
    blank = len(columns) - mapped
    message = f"Mapped {mapped} of {len(columns)} output columns"
    if blank:
        message += f" ({blank} unmapped, exported as NULL)"
    return {"message": message, "payload": {"rows": rows, "mapped": mapped, "blank": blank}}


def _do_validate(con, job_id, job, schema, columns, output_dir) -> dict[str, Any]:
    checked = [c for c in columns if c["regex"] or c["required"]]
    validator.run(con, columns)
    return {
        "message": f"Validation passed — {len(checked)} of {len(columns)} columns checked",
        "payload": {"checked": [c["name"] for c in checked]},
    }


def _do_export(con, job_id, job, schema, columns, output_dir) -> dict[str, Any]:
    result = exporter.run(con, output_dir)
    return {
        "message": f"Export complete → {result['output_path']}",
        "columns": {"rows_out": result["rows_out"]},
        "payload": result,
    }


_STEP_RUNNERS: dict[Step, Callable[..., dict[str, Any]]] = {
    Step.IMPORT: _do_import,
    Step.PRECONDITION: _do_precondition,
    Step.MAP: _do_map,
    Step.VALIDATE: _do_validate,
    Step.EXPORT: _do_export,
}


# ------------------------------------------------------------------- bookkeeping


#: Where a resume re-enters after each step fails. Usually the step itself — its work
#: never completed, and everything before it is still sitting in `work.duckdb`.
#:
#: VALIDATE is the exception, and it matters: the step has no configuration of its own,
#: so every fix for a validation failure is a change to a *mapping*. Re-entering at
#: VALIDATE would re-check the `mapped` table built from the expression that just
#: failed, and report the identical failure forever. Its input has to be rebuilt first.
RESUME_FROM: dict[Step, Step] = {
    Step.IMPORT: Step.IMPORT,
    Step.PRECONDITION: Step.PRECONDITION,
    Step.MAP: Step.MAP,
    Step.VALIDATE: Step.MAP,
    Step.EXPORT: Step.EXPORT,
}


def _remaining(job: dict[str, Any]) -> tuple[Step, ...]:
    """The steps still to run, for a fresh job or a resumed one."""
    current = job.get("current_step")
    if not current or job["status"] not in (JobStatus.INTERRUPTED.value, JobStatus.PAUSED.value):
        return STEPS
    return STEPS[STEPS.index(RESUME_FROM[Step(current)]):]


def _start_message(step: Step, job: dict[str, Any], schema: dict[str, Any]) -> str:
    if step is Step.IMPORT:
        return f"Import started — {Path(job['input_path']).name}"
    return f"{step.value.capitalize()} started"


def _emit(job_id: int, kind: JobEventKind, step: Step | None, message: str,
          *, field: str | None = None, payload: dict[str, Any] | None = None) -> None:
    with connection.transaction() as conn:
        job_service.record_event(conn, job_id, kind=kind, message=message, step=step,
                                 field_name=field, payload=payload)


def _handle_failure(job_id: int, step: Step, exc: errors.StepError) -> dict[str, Any]:
    """Record the issue and stop. The `AgentOrchestrator.handle(issue)` branch of §4's
    diagram goes here; until it exists, every issue exhausts a budget of zero."""
    error_class = errors.classify(exc)
    key = errors.issue_key(step, exc.field, error_class)
    summary = f"{step.value.capitalize()} failed — {exc}"

    payload = {**exc.payload, "issue_key": key, "error_class": error_class.value}
    _emit(job_id, JobEventKind.ERROR, step, summary, field=exc.field, payload=payload)
    _emit(job_id, JobEventKind.INTERRUPT, None,
          "Interrupted — no retry budget left for this issue",
          payload={"issue_key": key})

    job_service.update(
        job_id,
        status=JobStatus.INTERRUPTED.value,
        current_step=step.value,
        current_field=exc.field,
        error_summary=summary,
        finished_at=clock.iso_now(),
    )
    with connection.transaction() as conn:
        event_service.record(
            conn,
            actor=EventActor.SYSTEM,
            verb=EventVerb.INTERRUPTED,
            object_type=EventObjectType.JOB,
            object_id=job_id,
            summary=summary,
            detail={"issue_key": key},
        )
    return job_service.get(job_id)


def _finish(job_id: int, job: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    job_service.update(
        job_id,
        status=JobStatus.FINISHED.value,
        current_step=None,
        current_field=None,
        finished_at=clock.iso_now(),
    )
    done = job_service.get(job_id)
    with connection.transaction() as conn:
        event_service.record(
            conn,
            actor=EventActor.SYSTEM,
            verb=EventVerb.RAN,
            object_type=EventObjectType.JOB,
            object_id=job_id,
            summary=(f"{Path(job['input_path']).name} → {done['rows_out']:,} rows "
                     f"via {schema['system_name']}"),
            detail={"rows_in": done["rows_in"], "rows_kept": done["rows_kept"],
                    "rows_out": done["rows_out"], "output_dir": done["output_dir"]},
        )
    return done
