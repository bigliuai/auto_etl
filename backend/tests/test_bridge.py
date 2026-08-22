"""`agent.bridge.run` — the seam every task crosses (agent-design_v1 §2.2, §11).

Only `stub` mode and the shared error paths are covered here: `bridge` mode needs a
live OpenClaw Gateway with a registered agent, which is not something a unit test
suite can assume exists. That path was verified by hand — see the conversation, or
`infra/openclaw/agents.yaml`'s registration steps — and belongs in a manual or
infra-level check, not here.
"""

from __future__ import annotations

import pytest

from app.agent import bridge


def test_stub_mode_replays_the_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOETL_AGENT_MODE", "stub")
    proposal = bridge.run("identify", {"file_id": 1})
    assert proposal["task"] == "identify"
    assert proposal["file_id"] == 1
    assert proposal["master_schema_id"] == 1
    assert any(row["master_field"] == "dob" for row in proposal["alignment"])


def test_stub_mode_replays_the_map_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOETL_AGENT_MODE", "stub")
    proposal = bridge.run("map", {"input_schema_id": 1, "master_field_id": 3})
    assert proposal["task"] == "map"
    assert proposal["master_field_id"] == 3
    assert proposal["source_fields"] == ["dob"]


def test_stub_mode_replays_the_repair_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOETL_AGENT_MODE", "stub")
    proposal = bridge.run("repair", {"job_id": 1, "issue_key": "validate:dob:regex_fail"})
    assert proposal["task"] == "repair"
    assert proposal["job_id"] == 1
    assert proposal["target_type"] == "mapping"
    assert proposal["verified"]["rows_fail"] == 0


def test_stub_mode_validates_the_fixture_against_the_proposal_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """A hand-edited fixture that no longer matches the schema fails loudly, at
    `bridge.run`, rather than handing a malformed dict downstream."""
    monkeypatch.setenv("AUTOETL_AGENT_MODE", "stub")
    monkeypatch.setattr(bridge, "FIXTURES_DIR", tmp_path)
    (tmp_path / "identify.file-99.json").write_text('{"task": "identify", "file_id": 99}')

    with pytest.raises(Exception):  # pydantic.ValidationError — missing required fields
        bridge.run("identify", {"file_id": 99})


def test_stub_mode_raises_a_clear_error_when_no_fixture_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTOETL_AGENT_MODE", "stub")
    with pytest.raises(bridge.BridgeError, match="no stub fixture"):
        bridge.run("identify", {"file_id": 999999})


def test_direct_mode_is_not_implemented_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOETL_AGENT_MODE", "direct")
    with pytest.raises(bridge.BridgeError, match="not implemented"):
        bridge.run("identify", {"file_id": 1})


def test_an_unknown_mode_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOETL_AGENT_MODE", "telepathy")
    with pytest.raises(bridge.BridgeError, match="unknown AUTOETL_AGENT_MODE"):
        bridge.run("identify", {"file_id": 1})


def test_an_unknown_task_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOETL_AGENT_MODE", "stub")
    with pytest.raises(bridge.BridgeError, match="unknown task"):
        bridge.run("triage", {"file_id": 1})
