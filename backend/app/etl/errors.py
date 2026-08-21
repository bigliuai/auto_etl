"""Turn a raised exception into the closed `error_class` vocabulary, and compose the
issue key the retry budget is counted against (§3.13).

The key is `<step>:<field or empty>:<error_class>` and it has to be *deterministic*:
the budget manager decrements per key, so the same failure recurring has to produce the
same string or a retry loop would look like a new problem every time and never
interrupt. That is also why classification reads the message rather than the exception
type — DuckDB raises the same handful of Python exceptions for everything.
"""

from __future__ import annotations

from ..models.enums import ErrorClass, Step


class StepError(Exception):
    """A step failed in a way worth classifying. Carries the field it was working on
    (MAP and VALIDATE are per-field) so the issue key can name it."""

    def __init__(self, message: str, *, field: str | None = None,
                 error_class: ErrorClass | None = None,
                 payload: dict | None = None) -> None:
        super().__init__(message)
        self.field = field
        self.error_class = error_class
        self.payload = payload or {}


#: Matched against the lowercased message, first hit wins. Ordered by specificity:
#: 'binder error' would also swallow a cast failure if it came first.
_SIGNATURES: tuple[tuple[str, ErrorClass], ...] = (
    ("could not convert", ErrorClass.CAST_ERROR),
    ("conversion error", ErrorClass.CAST_ERROR),
    ("invalid input error", ErrorClass.CAST_ERROR),
    ("codepoint", ErrorClass.ENCODING_ERROR),
    ("invalid unicode", ErrorClass.ENCODING_ERROR),
    ("byte order mark", ErrorClass.ENCODING_ERROR),
    ("expected", ErrorClass.COLUMN_COUNT),          # "expected 4 columns but found 1"
    ("sniffing file", ErrorClass.DELIMITER_MISMATCH),
    ("delimiter", ErrorClass.DELIMITER_MISMATCH),
    ("binder error", ErrorClass.SQL_SYNTAX),
    ("parser error", ErrorClass.SQL_SYNTAX),
    ("catalog error", ErrorClass.SQL_SYNTAX),
)


def classify(exc: Exception) -> ErrorClass:
    if isinstance(exc, StepError) and exc.error_class is not None:
        return exc.error_class
    text = str(exc).lower()
    for signature, error_class in _SIGNATURES:
        if signature in text:
            return error_class
    return ErrorClass.UNKNOWN


def first_line(exc: Exception) -> str:
    """DuckDB's first sentence — the one that names what went wrong.

    Everything after it is a LINE/caret block pointing into SQL nobody typed. Three
    steps wrote this out identically and a fourth inlined the same slice, so a message
    that reads well in MAP could read differently in EXPORT for no reason.
    """
    text = str(exc).strip()
    return text.splitlines()[0] if text else exc.__class__.__name__


def issue_key(step: Step, field: str | None, error_class: ErrorClass) -> str:
    """`import::delimiter_mismatch`, `validate:dob:regex_fail`. The empty middle is
    deliberate — a step-level issue and a field-level one must never share a key."""
    return f"{step.value}:{field or ''}:{error_class.value}"
