"""The autonomy dial (§2.4) and its resolution (§3.3).

Three tiers — job, schema, global — of which two exist so far, plus the rule that makes
the whole thing trustworthy: the job copies the resolved policy, so turning the dial
afterwards cannot rewrite what a finished run was allowed to do.
"""

from __future__ import annotations

import pytest

from app.db import connection
from app.models.enums import AutonomyMode
from app.services import autonomy, job_service, schema_service

EXPRESSIONS = {
    "member_id": "member_id",
    "dob": "TRY_CAST(dob AS DATE)::VARCHAR",
    "claim_amount": "TRY_CAST(paid_amt AS DECIMAL(12,2))",
}


def _resolve(override: str | None) -> autonomy.Policy:
    """Resolution takes a schema dict, not a schema id — so most of these need no row."""
    with connection.read() as conn:
        return autonomy.resolve(conn, {"autonomy_override": override})


def _committed_schema(added_file: dict, committed_master: dict, user: dict, **patch) -> dict:
    """The only state a job may be created from. Mirrors test_engine's helper."""
    schema = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )
    for mapping in schema["mappings"]:
        if expression := EXPRESSIONS.get(mapping["master_field_name"]):
            schema_service.set_mapping(
                schema["id"], mapping["master_field_id"],
                {"expression_sql": expression}, user=user,
            )
    if patch:
        schema_service.update_input(schema["id"], patch, user=user)
    return schema_service.commit_input(schema["id"], user=user)


# ------------------------------------------------------------------ the grammar


@pytest.mark.parametrize(
    "token,expected",
    [
        ("manual", autonomy.Override(AutonomyMode.MANUAL)),
        ("review", autonomy.Override(AutonomyMode.REVIEW)),
        ("auto", autonomy.Override(AutonomyMode.AUTO)),
        ("auto:0", autonomy.Override(AutonomyMode.AUTO, 0)),
        ("auto:3", autonomy.Override(AutonomyMode.AUTO, 3)),
        ("  auto:3  ", autonomy.Override(AutonomyMode.AUTO, 3)),
        (None, None),
        ("", None),
        ("   ", None),
    ],
)
def test_the_override_grammar(token: str | None, expected: autonomy.Override | None) -> None:
    assert autonomy.parse_override(token) == expected


@pytest.mark.parametrize("token", ["autopilot:2", "auto:", "auto:x", "auto:-1", "review:3", "on"])
def test_a_token_nobody_can_read_is_refused(token: str) -> None:
    """Refused rather than ignored — the whole reason this grammar moved out of the
    reader is that a typo used to be accepted, dropped, and read back as policy."""
    with pytest.raises(ValueError):
        autonomy.parse_override(token)


# ------------------------------------------------------------------ resolution


def test_the_seed_is_the_last_tier(data_dir) -> None:
    """A schema with no override runs at the dial, and the dial ships at review — which
    spends no budget, whatever number the row is carrying."""
    assert _resolve(None) == (AutonomyMode.REVIEW, 0)
    assert autonomy.get()["retry_budget"] == 2


def test_a_schema_override_beats_the_dial(data_dir) -> None:
    assert _resolve("auto:3") == (AutonomyMode.AUTO, 3)


def test_the_dial_is_what_an_unoverridden_schema_gets(data_dir) -> None:
    autonomy.update(mode=AutonomyMode.AUTO, retry_budget=4)
    assert _resolve(None) == (AutonomyMode.AUTO, 4)


def test_a_bare_auto_inherits_the_dials_number(data_dir) -> None:
    """`auto` names a mode and no budget, so the budget is the dial's stored one — even
    though the dial itself is on review, where that number is spent by nobody."""
    dial = autonomy.get()
    assert (dial["autonomy"], dial["retry_budget"]) == ("review", 2)
    assert _resolve("auto") == (AutonomyMode.AUTO, 2)


@pytest.mark.parametrize("override", ["manual", "review"])
def test_neither_attended_mode_carries_a_budget(data_dir, override: str) -> None:
    """Both stop at the first issue and wait for a human. A retry count under either
    would read, in the job header, as a promise the mode does not keep."""
    autonomy.update(mode=AutonomyMode.AUTO, retry_budget=4)
    assert _resolve(override) == (AutonomyMode(override), 0)


def test_a_malformed_override_falls_back_rather_than_failing(data_dir) -> None:
    """Written around the validation, or predating it. One bad character in one column
    must not take a whole feed's jobs down."""
    assert _resolve("autopilot:2") == (AutonomyMode.REVIEW, 0)


# ------------------------------------------------------------------ the job copies it


def test_a_job_keeps_the_policy_it_was_created_under(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """§3.11's whole point: the resolved values are copied onto the row, so turning the
    dial mid-demo cannot retroactively rewrite what a finished job was allowed to do."""
    autonomy.update(mode=AutonomyMode.AUTO, retry_budget=3, user=user)
    schema = _committed_schema(added_file, committed_master, user)

    job = job_service.create(schema["id"], inbox_file_id=added_file["id"], user=user)
    assert (job["autonomy_mode"], job["retry_budget"]) == ("auto", 3)

    autonomy.update(mode=AutonomyMode.MANUAL, user=user)
    assert job_service.get(job["id"])["autonomy_mode"] == "auto"


def test_the_schemas_override_reaches_the_job(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    schema = _committed_schema(
        added_file, committed_master, user, autonomy_override="auto:5"
    )
    job = job_service.create(schema["id"], inbox_file_id=added_file["id"], user=user)
    assert (job["autonomy_mode"], job["retry_budget"]) == ("auto", 5)


# ------------------------------------------------------------------ the schema's dial


def test_a_schema_override_is_validated_on_the_way_in(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    schema = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )
    with pytest.raises(schema_service.Invalid, match="autonomy override"):
        schema_service.update_input(schema["id"], {"autonomy_override": "autopilot:2"}, user=user)


def test_turning_a_schemas_dial_does_not_de_commit_it(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """Policy, not content. De-committing a live feed because someone moved its dial
    would stop the feed over a decision about a schema already reviewed."""
    schema = _committed_schema(added_file, committed_master, user)
    assert schema["status"] == "committed"

    updated = schema_service.update_input(
        schema["id"], {"autonomy_override": "auto:2"}, user=user
    )
    assert updated["status"] == "committed"
    assert updated["autonomy_override"] == "auto:2"


# ------------------------------------------------------------------ /settings


def test_get_settings_reports_the_seeded_dial(client) -> None:
    body = client.get("/api/settings").json()
    assert body["autonomy"] == "review"
    assert body["retry_budget"] == 2
    assert body["label"] == "Review-first"


def test_patch_turns_the_dial_and_names_it(client) -> None:
    body = client.patch("/api/settings", json={"autonomy": "auto", "retry_budget": 3}).json()
    assert (body["autonomy"], body["retry_budget"], body["label"]) == ("auto", 3, "Autopilot·3")
    assert client.get("/api/settings").json()["label"] == "Autopilot·3"


def test_patch_is_partial(client) -> None:
    client.patch("/api/settings", json={"autonomy": "auto", "retry_budget": 3})
    body = client.patch("/api/settings", json={"retry_budget": 5}).json()
    assert (body["autonomy"], body["retry_budget"]) == ("auto", 5)


@pytest.mark.parametrize(
    "patch", [{"autonomy": "autopilot"}, {"retry_budget": -1}, {"autonomy": "auto:2"}]
)
def test_the_dial_has_only_the_positions_it_has(client, patch: dict) -> None:
    assert client.patch("/api/settings", json=patch).status_code == 422


def test_turning_the_dial_is_audited(client) -> None:
    client.patch("/api/settings", json={"autonomy": "auto", "retry_budget": 3})
    events = client.get("/api/feed").json()["events"]
    settings_events = [e for e in events if e["object_type"] == "settings"]
    assert len(settings_events) == 1
    assert settings_events[0]["summary"].endswith("set the default policy to Autopilot·3")
    assert settings_events[0]["detail"]["changed"] == ["autonomy", "retry_budget"]


def test_a_patch_that_changes_nothing_is_not_an_edit(client) -> None:
    """The dial PATCHes its whole state; a UI that does that will otherwise fill the
    audit feed with edits nobody made. Same rule as the Studio's metadata form."""
    client.patch("/api/settings", json={"autonomy": "review", "retry_budget": 2})
    events = client.get("/api/feed").json()["events"]
    assert [e for e in events if e["object_type"] == "settings"] == []
