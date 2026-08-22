"""Autonomy resolution (§3.3): jobs.autonomy_mode -> input_schemas.autonomy_override
-> default_settings.autonomy. First non-null wins; the job stores the RESOLVED
value so later dial changes cannot rewrite history.

The `default_settings` row lives here too, rather than in a settings service of its
own, because §3.3 is the autonomy dial and nothing else. A module named for settings in
general would be an open invitation to move a filesystem root into it, and those cannot
move: infra/openshell/policy.yaml grants the agent's sandbox its scopes against the
literal paths in core/config.py.

The grammar of the per-schema override is here for the same reason. §3.8 stores it as
one human-editable string — `auto:2` packs mode and budget together — so the writer
(schema_service's PATCH) and the reader (`resolve`) have to agree about what a valid one
looks like. They did not: the reader treated anything it could not parse as absent, so a
typo'd `autopilot:2` ran the schema at the global default while the Studio went on
showing the text someone typed.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, NamedTuple

from ..core import clock
from ..db import connection
from ..models.enums import AutonomyMode, EventObjectType, EventVerb, autonomy_label
from . import event_service

class Policy(NamedTuple):
    """A resolved (mode, budget) pair, ready to be copied onto a job row.

    A NamedTuple because every caller wants both halves and most want them unpacked;
    `mode, budget = resolve(...)` is the shape the code already had.
    """

    mode: AutonomyMode
    retry_budget: int


@dataclass(frozen=True)
class Override:
    """What `input_schemas.autonomy_override` says, before the global row fills in what
    it left out. `retry_budget` is None for a bare `auto`: the token named a mode and no
    number, and the number it did not name is the global one."""

    mode: AutonomyMode
    retry_budget: int | None = None


def _policy(mode: AutonomyMode, retry_budget: int) -> Policy:
    """A retry budget belongs to `auto` alone.

    Manual and review both stop at the first issue and wait for a human, so a count of
    attempts under either is a number nothing reads — and one that would read, in the
    job header, as a promise the mode does not keep. The stored global budget is left
    alone: it is what the dial remembers for the next time it points at autopilot.
    """
    return Policy(mode, max(0, retry_budget) if mode is AutonomyMode.AUTO else 0)


def parse_override(token: str | None) -> Override | None:
    """The per-schema override as a mode and maybe a budget; None when there is none.

    Raises ValueError on a token that is neither — a schema patch is refused with that
    message, and `resolve` is deliberately more forgiving. See the module docstring.
    """
    raw = (token or "").strip()
    if not raw:
        return None

    name, sep, budget = raw.partition(":")
    try:
        mode = AutonomyMode(name.strip())
    except ValueError:
        raise ValueError(
            f"{raw!r} is not an autonomy override — expected manual, review, "
            "auto, or auto:N"
        ) from None

    if not sep:
        return Override(mode)
    budget = budget.strip()
    if mode is not AutonomyMode.AUTO:
        # Refused rather than ignored: `review:3` is someone expecting three attempts
        # under a mode that never takes one, and silently dropping the number leaves
        # them reading their own typed text back as confirmation.
        raise ValueError(f"only auto takes a retry budget, not {mode.value}")
    if not budget.isdigit():
        raise ValueError(f"{budget!r} is not a retry budget — expected auto:N, N >= 0")
    return Override(mode, int(budget))


def global_policy(conn: sqlite3.Connection) -> Policy:
    """The dial's own position, resolved. Takes an open connection because the one
    caller that matters reads it inside the transaction that creates the job."""
    row = _row(conn)
    return _policy(AutonomyMode(row["autonomy"]), row["retry_budget"])


def resolve(conn: sqlite3.Connection, schema: dict[str, Any]) -> Policy:
    """The policy one job runs under: the schema's override where it has one, the
    global dial where it does not.

    Called once, at job creation, and the result is copied onto the row rather than
    referenced (§3.11) — which is the whole reason turning the dial mid-demo cannot
    retroactively rewrite what a finished job was allowed to do.
    """
    row = _row(conn)
    try:
        override = parse_override(schema.get("autonomy_override"))
    except ValueError:
        # A malformed token predates this validation, or was written around it. Running
        # at the global default is the conservative reading; refusing to create the job
        # would take a whole feed down over one bad character in one column.
        override = None

    if override is None:
        return _policy(AutonomyMode(row["autonomy"]), row["retry_budget"])
    # The dial's *stored* budget, not `global_policy`'s resolved one. A schema that says
    # `auto` while the dial sits at review is asking to inherit the number, and the
    # resolved global has already zeroed that number on account of a mode this schema
    # just overrode — which would hand autopilot a budget of 0 and no AI fixes at all.
    budget = row["retry_budget"] if override.retry_budget is None else override.retry_budget
    return _policy(override.mode, budget)


# ------------------------------------------------------------------ the row itself


def _row(conn: sqlite3.Connection) -> dict[str, Any]:
    """The singleton, which schema.sql seeds — so this never has to invent one."""
    row = conn.execute("SELECT * FROM default_settings WHERE id = 1").fetchone()
    if row is None:                      # an app.db older than the seed
        conn.execute(
            "INSERT INTO default_settings (id, autonomy, retry_budget, updated_at) "
            "VALUES (1, ?, 2, ?)",
            (AutonomyMode.REVIEW.value, clock.iso_now()),
        )
        row = conn.execute("SELECT * FROM default_settings WHERE id = 1").fetchone()
    return dict(row)


def get() -> dict[str, Any]:
    """The dial as stored, for GET /settings."""
    with connection.read() as conn:
        return _row(conn)


def update(
    *,
    mode: AutonomyMode | None = None,
    retry_budget: int | None = None,
    user: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Turn the dial. Both halves are optional; whichever is given wins.

    A patch that changes nothing records nothing. The Studio's metadata form taught the
    same lesson (`schema_service._moves`): a UI that PATCHes its whole state on every
    interaction will otherwise fill the audit feed with edits nobody made.
    """
    with connection.transaction() as conn:
        row = _row(conn)
        changes = {
            column: value
            for column, value in (("autonomy", mode.value if mode else None),
                                  ("retry_budget", retry_budget))
            if value is not None and value != row[column]
        }
        if not changes:
            return row

        now = clock.iso_now()
        sets = ", ".join(f"{c} = ?" for c in changes)
        conn.execute(
            f"UPDATE default_settings SET {sets}, updated_at = ?, updated_by = ? WHERE id = 1",
            (*changes.values(), now, user["id"] if user else None),
        )
        row = _row(conn)

        event_service.record(
            conn,
            user=user,
            verb=EventVerb.EDITED,
            object_type=EventObjectType.SETTINGS,
            object_id=1,
            summary=(
                f"{event_service.actor_name(user)} set the default policy to "
                f"{autonomy_label(AutonomyMode(row['autonomy']), row['retry_budget'])}"
            ),
            detail={"changed": sorted(changes)} | changes,
        )
        return row
