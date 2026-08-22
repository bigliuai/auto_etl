"""The enum catalogue (§3.14) as Python enums — one source of truth shared by the
SQL CHECK constraints, the API payloads, the agent proposal schemas, and the UI.

actor · verb · object_type · inbox_file status · match_method · schema status ·
file_format · confidence · job status · step · autonomy_mode · job_event kind ·
target_type · error_class · intervention outcome · source

Written out in full even though only the first four are exercised today. These are
CHECK vocabularies: SQLite cannot widen one without rebuilding the table, so the cost
of getting them wrong later is real, and the cost of writing them now is a constant.

`str, Enum` so a member serialises as its value everywhere — sqlite3 binds it, Pydantic
emits it, and `json.dumps` accepts it without a custom encoder.
"""

from __future__ import annotations

from enum import Enum


class EventActor(str, Enum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"          # scheduler, budget manager


class EventVerb(str, Enum):
    CREATED = "created"
    EDITED = "edited"
    COMMITTED = "committed"
    DELETED = "deleted"
    RAN = "ran"
    PAUSED = "paused"
    RESUMED = "resumed"
    FIXED = "fixed"
    PROPOSED = "proposed"
    INTERRUPTED = "interrupted"
    MATCHED = "matched"
    LOGIN = "login"
    LOGOUT = "logout"


class EventObjectType(str, Enum):
    MASTER_SCHEMA = "master_schema"
    INPUT_SCHEMA = "input_schema"
    MAPPING = "mapping"
    FIELD = "field"
    JOB = "job"
    FILE = "file"
    SESSION = "session"
    SETTINGS = "settings"


class InboxFileStatus(str, Enum):
    RECEIVED = "received"
    FINGERPRINTED = "fingerprinted"
    MATCHED = "matched"
    DRAFTING = "drafting"
    NEEDS_REVIEW = "needs_review"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"       # unreadable, or zero rows


class MatchMethod(str, Enum):
    PATTERN_STRUCTURE = "pattern+structure"   # deterministic, no LLM involved
    AGENT = "agent"
    HUMAN = "human"
    NONE = "none"


class SchemaStatus(str, Enum):
    DRAFT = "draft"
    COMMITTED = "committed"
    ARCHIVED = "archived"       # input schemas only


class FileFormat(str, Enum):
    CSV = "csv"                 # any delimited text
    PARQUET = "parquet"
    FIXED = "fixed"             # fixed-width


class Confidence(str, Enum):
    HIGH = "high"
    MED = "med"
    LOW = "low"


class JobStatus(str, Enum):
    SCHEDULED = "scheduled"
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    INTERRUPTED = "interrupted"
    FINISHED = "finished"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Step(str, Enum):
    IMPORT = "import"
    PRECONDITION = "precondition"
    MAP = "map"
    VALIDATE = "validate"
    EXPORT = "export"


class AutonomyMode(str, Enum):
    MANUAL = "manual"
    REVIEW = "review"
    AUTO = "auto"


#: §2.4's names for the three positions, and the one place they are written.
_AUTONOMY_LABELS = {AutonomyMode.MANUAL: "Manual", AutonomyMode.REVIEW: "Review-first"}


def autonomy_label(mode: AutonomyMode, retry_budget: int) -> str:
    """How §2.4 names one policy on screen: Manual · Review-first · Autopilot·N.

    Here rather than in services/autonomy because three payloads carry it — the dial,
    the job header, the audit summary — and a mode is not a sentence on its own: the
    budget is half of what `auto` means. The frontend reads the composed string for the
    same reason it reads a schema's projected name, having once rendered its own and
    been wrong about every pipe-delimited feed.
    """
    if mode is AutonomyMode.AUTO:
        return f"Autopilot·{retry_budget}"
    return _AUTONOMY_LABELS[mode]


class JobEventKind(str, Enum):
    STEP_START = "step_start"
    STEP_OK = "step_ok"
    ERROR = "error"
    AI_PROPOSAL = "ai_proposal"
    AI_FIX = "ai_fix"
    HUMAN_FIX = "human_fix"
    PAUSE = "pause"
    RESUME = "resume"
    INTERRUPT = "interrupt"
    EXPORT = "export"
    INFO = "info"


class TargetType(str, Enum):
    METADATA = "metadata"
    MAPPING = "mapping"
    PRECONDITION = "precondition"


class ErrorClass(str, Enum):
    DELIMITER_MISMATCH = "delimiter_mismatch"
    ENCODING_ERROR = "encoding_error"
    COLUMN_COUNT = "column_count"
    CAST_ERROR = "cast_error"
    REGEX_FAIL = "regex_fail"
    NULL_IN_REQUIRED = "null_in_required"
    SQL_SYNTAX = "sql_syntax"
    UNKNOWN = "unknown"


class InterventionOutcome(str, Enum):
    PROPOSED = "proposed"
    APPLIED = "applied"
    FIXED = "fixed"
    FAILED = "failed"
    REVERTED = "reverted"
    REJECTED = "rejected"


class Source(str, Enum):
    AGENT = "agent"
    USER = "user"
