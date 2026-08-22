"""The agent tool surface (design §7): read_sample, list_masters, get_master,
test_filename_pattern, check_expression, preview_expression, write_proposal.

Unauthenticated on purpose (see agent_tools.py's docstring) — these tests just reuse
the `client` fixture's session for convenience, since the routes don't check it
either way. Master/file setup goes through the client's own HTTP surface, the same
way test_schemas_api.py does it, rather than the `user`/`committed_master`/
`added_file` fixtures: those call `auth_service.register` directly and collide with
the `client` fixture's own registration of the same test user.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

MASTER = {
    "name": "claims_master",
    "description": "Canonical claims feed",
    "fields": [
        {"name": "member_id", "dtype": "VARCHAR", "required": True},
        {"name": "full_name", "dtype": "VARCHAR", "required": False},
        {"name": "dob", "dtype": "DATE", "regex": r"^\d{4}-\d{2}-\d{2}$", "required": True},
        {"name": "claim_amount", "dtype": "DECIMAL(12,2)", "required": True},
        {"name": "plan_code", "dtype": "VARCHAR", "required": False},
    ],
}


def _committed_master(client: TestClient) -> dict:
    master = client.post("/api/schemas/master", json=MASTER).json()
    return client.post(f"/api/schemas/master/{master['id']}/commit").json()


def _added_file(client: TestClient, csv_file: Path) -> dict:
    res = client.post("/api/inbox/add", json={"path": str(csv_file)})
    assert res.status_code == 201, res.text
    return res.json()["added"][0]


def _drafted(client: TestClient, csv_file: Path, master: dict) -> dict:
    file_row = _added_file(client, csv_file)
    res = client.post(
        "/api/schemas/input/from-file",
        json={"file_id": file_row["id"], "vendor": "Acme", "master_schema_id": master["id"]},
    )
    assert res.status_code == 201, res.text
    return res.json()


def _field_id(drafted: dict, name: str) -> int:
    return next(m["master_field_id"] for m in drafted["mappings"] if m["master_field_name"] == name)


# --------------------------------------------------------------------- read_sample


def test_read_sample_returns_the_files_head(client: TestClient, csv_file: Path) -> None:
    file_row = _added_file(client, csv_file)
    res = client.get("/api/agent-tools/read_sample", params={"file_id": file_row["id"]})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["file_id"] == file_row["id"]
    assert "claim_id,member_id,dob,paid_amt" in body["text"]


def test_read_sample_404s_on_an_unknown_file(client: TestClient) -> None:
    res = client.get("/api/agent-tools/read_sample", params={"file_id": 999999})
    assert res.status_code == 404, res.text


# -------------------------------------------------------------- masters: list, get


def test_list_masters_returns_only_committed_ones(client: TestClient) -> None:
    master = _committed_master(client)
    res = client.get("/api/agent-tools/list_masters")
    assert res.status_code == 200, res.text
    body = res.json()
    assert {"id", "name", "description"} <= body[0].keys()
    assert any(m["id"] == master["id"] for m in body)


def test_get_master_returns_the_full_field_list(client: TestClient) -> None:
    master = _committed_master(client)
    res = client.get(f"/api/agent-tools/get_master/{master['id']}")
    assert res.status_code == 200, res.text
    body = res.json()
    names = {f["name"] for f in body["fields"]}
    assert names == {"member_id", "full_name", "dob", "claim_amount", "plan_code"}
    dob = next(f for f in body["fields"] if f["name"] == "dob")
    assert dob["required"] is True
    assert dob["regex"] == r"^\d{4}-\d{2}-\d{2}$"


def test_get_master_404s_on_an_unknown_master(client: TestClient) -> None:
    res = client.get("/api/agent-tools/get_master/999999")
    assert res.status_code == 404, res.text


# ------------------------------------------------------------- test_filename_pattern


def test_filename_pattern_reports_matches_against_inbox_files(
    client: TestClient, csv_file: Path
) -> None:
    _added_file(client, csv_file)
    res = client.post(
        "/api/agent-tools/test_filename_pattern",
        json={"pattern": r"^acme_claims_\d{4}\.csv$"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["valid"] is True
    assert body["matches"] == ["acme_claims_0817.csv"]
    assert body["total"] == 1


def test_filename_pattern_reports_an_invalid_regex_without_a_500(client: TestClient) -> None:
    res = client.post("/api/agent-tools/test_filename_pattern", json={"pattern": "[unclosed"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["valid"] is False
    assert body["matches"] == []


# ----------------------------------------------------------------- check_expression


def test_check_expression_matches_the_studios_own_check(client: TestClient, csv_file: Path) -> None:
    drafted = _drafted(client, csv_file, _committed_master(client))
    res = client.post(
        "/api/agent-tools/check_expression",
        json={"input_schema_id": drafted["id"], "expression": "dob"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is True


def test_check_expression_surfaces_duckdbs_own_error(client: TestClient, csv_file: Path) -> None:
    drafted = _drafted(client, csv_file, _committed_master(client))
    res = client.post(
        "/api/agent-tools/check_expression",
        json={"input_schema_id": drafted["id"], "expression": "no_such_column"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is False
    assert body["error"]


# --------------------------------------------------------------- preview_expression


def test_preview_expression_passes_a_well_formed_column(client: TestClient, csv_file: Path) -> None:
    drafted = _drafted(client, csv_file, _committed_master(client))
    res = client.post(
        "/api/agent-tools/preview_expression",
        json={
            "input_schema_id": drafted["id"],
            "master_field_id": _field_id(drafted, "dob"),
            "expression": "dob",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert body["rows"] == 2
    assert body["pass"] == 2
    assert body["fail"] == 0
    assert body["values"][0]["in"]["dob"] == "1990-01-01"
    assert body["values"][0]["out"] == "1990-01-01"
    assert body["values"][0]["ok"] is True


def test_preview_expression_catches_the_wrong_column(client: TestClient, csv_file: Path) -> None:
    """The wrong-column-right-shape gap §10 names — here it's the wrong *shape*, but
    the same tool call is what would catch a wrong-but-date-shaped column too."""
    drafted = _drafted(client, csv_file, _committed_master(client))
    res = client.post(
        "/api/agent-tools/preview_expression",
        json={
            "input_schema_id": drafted["id"],
            "master_field_id": _field_id(drafted, "dob"),
            "expression": "member_id",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert body["fail"] == 2
    assert all(v["ok"] is False for v in body["values"])


# ------------------------------------------------------------------- write_proposal


def test_write_proposal_writes_a_validated_identify_proposal(
    client: TestClient, csv_file: Path, data_dir: Path
) -> None:
    master = _committed_master(client)
    file_row = _added_file(client, csv_file)
    body: dict[str, Any] = {
        "file_id": file_row["id"],
        "vendor": "acme",
        "master_schema_id": master["id"],
        "confidence": "high",
        "filename_patterns": [r"^acme_claims_\d{4}\.csv$"],
        "field_names": None,
        "alignment": [
            {"master_field": "dob", "source_fields": ["dob"], "confidence": "high", "note": ""}
        ],
        "rationale": "Header carries the expected columns.",
    }
    res = client.post("/api/agent-tools/write_proposal", json={"task": "identify", "body": body})
    assert res.status_code == 200, res.text
    result = res.json()
    assert result["task"] == "identify"
    assert result["key"] == f"file-{file_row['id']}"

    # Verify it's readable via the GET endpoint
    get_res = client.get(f"/api/agent-tools/proposals/identify/{result['key']}")
    assert get_res.status_code == 200, get_res.text
    doc = get_res.json()
    assert doc["vendor"] == "acme"
    assert doc["confidence"] == "high"

    feed = client.get("/api/feed").json()
    assert any("agent proposed identify" in e["summary"] for e in feed["events"])


def test_write_proposal_rejects_a_malformed_map_proposal(client: TestClient, data_dir: Path) -> None:
    res = client.post(
        "/api/agent-tools/write_proposal",
        json={"task": "map", "body": {"input_schema_id": 1}},  # missing required fields
    )
    assert res.status_code == 400, res.text
    # Verify nothing was stored in MongoDB
    list_res = client.get("/api/agent-tools/proposals", params={"task": "map"})
    assert list_res.json() == []


def test_write_proposal_rejects_an_unknown_task(client: TestClient) -> None:
    res = client.post("/api/agent-tools/write_proposal", json={"task": "triage", "body": {}})
    assert res.status_code == 400, res.text
