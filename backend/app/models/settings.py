"""Pydantic models for the global autonomy dial (§2.4, §3.3)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .enums import AutonomyMode, autonomy_label


class SettingsPatch(BaseModel):
    """Either half of the dial, or both. Absent means unchanged, not cleared — there is
    no null position on a singleton row that every job creation has to read."""

    autonomy: AutonomyMode | None = None
    #: Per issue key, and only under `auto` (§2.4). 0 means the agent proposes nothing.
    retry_budget: int | None = Field(default=None, ge=0)


class SettingsOut(BaseModel):
    """The dial as stored, plus the name §2.4 gives that combination.

    `label` is composed here for the same reason the schema's projected name is composed
    on the server: the audit feed already renders this wording, and a second
    implementation in the frontend is a second wording waiting to drift from it.

    `retry_budget` is the stored number, not the effective one — under manual or review
    nothing spends it, but the dial has to remember where the stepper was for the next
    time it points at autopilot.
    """

    autonomy: AutonomyMode
    retry_budget: int
    label: str
    updated_at: str
    updated_by: int | None = None

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "SettingsOut":
        mode = AutonomyMode(row["autonomy"])
        return cls(
            autonomy=mode,
            retry_budget=row["retry_budget"],
            label=autonomy_label(mode, row["retry_budget"]),
            updated_at=row["updated_at"],
            updated_by=row.get("updated_by"),
        )
