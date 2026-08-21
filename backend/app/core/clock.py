"""§3.0's timestamp convention, in one place.

ISO-8601 UTC with a Z suffix is what every `*_at` column in schema.sql holds, and the
format string had been retyped in five modules. That is not merely repetitive: the ETL
engine had no copy of its own, so it reached across a package boundary for
`job_service._iso_now` — a private name, in a module it has no other reason to know
about. A shared convention with no shared home gets borrowed like that.

Named `clock` rather than `time` so nothing here can be mistaken for the stdlib module
of that name at a glance.
"""

from __future__ import annotations

from datetime import datetime, timezone

#: The one format. Sorts lexicographically, which is what lets `ORDER BY ts` mean
#: chronological order in every query that relies on it.
ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def now() -> datetime:
    """Timezone-aware UTC. Callers that need to do arithmetic — a session expiry, say —
    want this rather than the string."""
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.strftime(ISO_FORMAT)


def iso_now() -> str:
    """What almost every caller wants: this instant, ready to bind to a TEXT column."""
    return iso(now())
