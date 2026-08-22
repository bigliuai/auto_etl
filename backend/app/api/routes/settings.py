"""/settings — the global autonomy dial, backed by default_settings (§3.3).

Filesystem roots are NOT settings: they are deployment config in core.config, and the
OpenShell sandbox policy is written against the same literal paths.

Two verbs and no id, because §3.3 is a singleton row. There is no POST — the row is
seeded by schema.sql precisely so that every job creation has a last tier to fall back
to, and something that cannot be absent cannot be created either.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ...models.settings import SettingsOut, SettingsPatch
from ...services import autonomy
from .auth import current_user

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=SettingsOut)
def read_settings(_user: dict[str, Any] = Depends(current_user)) -> SettingsOut:
    return SettingsOut.from_row(autonomy.get())


@router.patch("", response_model=SettingsOut)
def patch_settings(
    body: SettingsPatch, user: dict[str, Any] = Depends(current_user)
) -> SettingsOut:
    """Turn the dial. Partial: the half that is absent stays where it was.

    Everything a bad request could be is a Pydantic failure — the mode is an enum and
    the budget is `ge=0`, both of which are also the table's CHECKs — so there is no
    refusal for this service to phrase and no exception family for errors.py to carry.
    """
    return SettingsOut.from_row(
        autonomy.update(mode=body.autonomy, retry_budget=body.retry_budget, user=user)
    )
