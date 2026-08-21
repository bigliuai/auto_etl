"""What a refused request means, stated once per service exception family.

Every route in the schema, inbox and job surfaces used to wrap its one service call in
the same four lines — `try: … except SomeError as exc: raise _http(exc) from exc` —
twenty times over, plus two hand-copies of the translator itself. The policy is worth
stating once; the plumbing is not worth stating at all.

Starlette resolves a handler by walking the raised exception's MRO, so registering the
base of each family catches every subclass and the dispatch below decides the code.
That is why the ordering in each tuple matters: `NotFound` and `NotEditable` are both
`SchemaError`, and the general case has to come last or it would swallow the two that
carry real information.

A route may still raise `HTTPException` directly, and several do — a job that is not
interrupted, a sample that has not been exported. Those are statements about *this*
endpoint rather than about the exception, and they belong at the call site.
"""

from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from ..services import intake, job_service, overrides, schema_service

#: Most specific first. The last entry of each is the family's default.
_POLICIES: tuple[tuple[type[Exception], tuple[tuple[type[Exception], int], ...]], ...] = (
    (
        schema_service.SchemaError,
        (
            (schema_service.NotFound, status.HTTP_404_NOT_FOUND),
            # An archived or committed row. Not a bad request — the caller asked for
            # something coherent that this schema's state does not allow.
            (schema_service.NotEditable, status.HTTP_409_CONFLICT),
            (schema_service.SchemaError, status.HTTP_400_BAD_REQUEST),
        ),
    ),
    (
        intake.IntakeError,
        (
            (intake.PathNotAllowed, status.HTTP_403_FORBIDDEN),
            (intake.PathNotFound, status.HTTP_404_NOT_FOUND),
            (intake.InboxFileNotFound, status.HTTP_404_NOT_FOUND),
            # TooManyFiles, and anything added later.
            (intake.IntakeError, status.HTTP_400_BAD_REQUEST),
        ),
    ),
    (
        job_service.JobError,
        (
            (job_service.JobNotFound, status.HTTP_404_NOT_FOUND),
            (job_service.JobConflict, status.HTTP_409_CONFLICT),
            (job_service.JobError, status.HTTP_400_BAD_REQUEST),
        ),
    ),
    (
        overrides.OverrideError,
        ((overrides.OverrideError, status.HTTP_409_CONFLICT),),
    ),
)


def _code_for(exc: Exception, rules: tuple[tuple[type[Exception], int], ...]) -> int:
    for kind, code in rules:
        if isinstance(exc, kind):
            return code
    return status.HTTP_400_BAD_REQUEST


def install(app: FastAPI) -> None:
    """Teach the app to answer each family with the right status code.

    The body is `{"detail": "<the exception's own message>"}`, which is what
    `HTTPException` produces and what the SPA's `request()` already reads. Services
    phrase their refusals for the person who will read them — "only a committed schema
    can claim a file" — and rewording that here would only make it vaguer.
    """
    for family, rules in _POLICIES:

        def handler(_: Request, exc: Exception, rules=rules) -> JSONResponse:
            return JSONResponse(
                status_code=_code_for(exc, rules), content={"detail": str(exc)}
            )

        app.add_exception_handler(family, handler)
