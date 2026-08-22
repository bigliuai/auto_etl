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
    path = Path(res.json()["path"])
    assert path.exists()
    assert path.parent == data_dir / "proposals" / "identify"

    feed = client.get("/api/feed").json()
    assert any("agent proposed identify" in e["summary"] for e in feed["events"])


def test_write_proposal_rejects_a_malformed_map_proposal(client: TestClient, data_dir: Path) -> None:
    res = client.post(
        "/api/agent-tools/write_proposal",
        json={"task": "map", "body": {"input_schema_id": 1}},  # missing required fields
    )
    assert res.status_code == 400, res.text
    assert not any((data_dir / "proposals").rglob("*.json"))


def test_write_proposal_rejects_an_unknown_task(client: TestClient) -> None:
    res = client.post("/api/agent-tools/write_proposal", json={"task": "triage", "body": {}})
    assert res.status_code == 400, res.text


# ------------------------------------------------------------------- repair's tools


def _interrupted_dob_job(sandbox: Path) -> tuple[dict, int]:
    """A real job, interrupted at VALIDATE on `dob` (15 rows, all badly formatted) —
    repair's tools need a job's actual `work.duckdb`, not a sample. Registers its own
    user dict rather than the `user`/`added_file`/`committed_master` fixtures, for the
    same reason `test_jobs_api.py` does: those call `auth_service.register` directly
    and collide with the `client` fixture's own registration of the same test user.
    """
    from app.etl import engine
    from app.services import intake, job_service, schema_service

    bad = sandbox / "dates.csv"
    rows = "\n".join(f"0101{1980 + i}" for i in range(15))
    bad.write_text(f"dob\n{rows}\n", encoding="utf-8")
    user = {"id": 1, "email": "sajil@dell.com", "display_name": "Sajil"}
    added = intake.add(str(bad), user=user)["added"][0]
    master = schema_service.create_master(
        "dates", "", [{"name": "dob", "dtype": "DATE", "regex": r"^\d{4}-\d{2}-\d{2}$", "required": True}], user=user,
    )
    master = schema_service.commit_master(master["id"], user=user)
    schema = schema_service.create_input_from_file(added["id"], "acme", master["id"], user=user)
    mapping = schema["mappings"][0]
    schema_service.set_mapping(
        schema["id"], mapping["master_field_id"],
        {"expression_sql": "TRY_CAST(dob AS DATE)::VARCHAR"}, user=user,
    )
    schema = schema_service.commit_input(schema["id"], user=user)
    interrupted = engine.run(
        job_service.create(schema["id"], inbox_file_id=added["id"], user=user)["id"]
    )
    assert interrupted["status"] == "interrupted"
    assert interrupted["current_field"] == "dob"
    return interrupted, mapping["master_field_id"]


def test_try_expression_runs_against_the_jobs_real_table(client: TestClient, sandbox: Path) -> None:
    job, _ = _interrupted_dob_job(sandbox)
    res = client.post(
        "/api/agent-tools/try_expression",
        json={"job_id": job["id"], "field": "dob", "expression": "strptime(dob, '%m%d%Y')::DATE"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["parses"] is True
    assert body["rows_total"] == 15
    assert body["rows_pass"] == 15
    assert body["rows_fail"] == 0


def test_try_expression_reports_rows_that_still_dont_pass(client: TestClient, sandbox: Path) -> None:
    """The committed expression is what interrupted this job — re-running it must
    reproduce the same failure, not a different one."""
    job, _ = _interrupted_dob_job(sandbox)
    res = client.post(
        "/api/agent-tools/try_expression",
        json={"job_id": job["id"], "field": "dob", "expression": "TRY_CAST(dob AS DATE)::VARCHAR"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["parses"] is True
    assert body["rows_fail"] == 15
    assert body["failures"] == ["NULL"] * 5


def test_try_expression_surfaces_a_syntax_error_without_a_500(client: TestClient, sandbox: Path) -> None:
    job, _ = _interrupted_dob_job(sandbox)
    res = client.post(
        "/api/agent-tools/try_expression",
        json={"job_id": job["id"], "field": "dob", "expression": "no_such_column"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["parses"] is False
    assert body["error"]


def test_try_expression_404s_on_an_unknown_job(client: TestClient) -> None:
    res = client.post(
        "/api/agent-tools/try_expression",
        json={"job_id": 999999, "field": "dob", "expression": "dob"},
    )
    assert res.status_code == 404, res.text


def test_try_expression_404s_on_an_unknown_field(client: TestClient, sandbox: Path) -> None:
    job, _ = _interrupted_dob_job(sandbox)
    res = client.post(
        "/api/agent-tools/try_expression",
        json={"job_id": job["id"], "field": "not_a_field", "expression": "dob"},
    )
    assert res.status_code == 404, res.text


def test_peek_rows_reads_the_jobs_raw_source(client: TestClient, sandbox: Path) -> None:
    job, _ = _interrupted_dob_job(sandbox)
    res = client.post(
        "/api/agent-tools/peek_rows",
        json={"job_id": job["id"], "columns": ["dob"], "where": "", "limit": 10},
    )
    assert res.status_code == 200, res.text
    rows = res.json()["rows"]
    assert len(rows) == 10
    assert all(set(r.keys()) == {"dob"} for r in rows)


def test_peek_rows_caps_the_limit_at_ten_regardless_of_what_was_asked(
    client: TestClient, sandbox: Path
) -> None:
    job, _ = _interrupted_dob_job(sandbox)
    res = client.post(
        "/api/agent-tools/peek_rows",
        json={"job_id": job["id"], "columns": ["dob"], "where": "", "limit": 500},
    )
    assert res.status_code == 200, res.text
    assert len(res.json()["rows"]) == 10


def test_peek_rows_rejects_an_empty_column_list(client: TestClient, sandbox: Path) -> None:
    job, _ = _interrupted_dob_job(sandbox)
    res = client.post(
        "/api/agent-tools/peek_rows",
        json={"job_id": job["id"], "columns": [], "where": "", "limit": 10},
    )
    assert res.status_code == 422, res.text


def test_resniff_file_returns_the_measured_fingerprint(client: TestClient, sandbox: Path) -> None:
    job, _ = _interrupted_dob_job(sandbox)
    res = client.get(f"/api/agent-tools/resniff_file/{job['id']}")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["job_id"] == job["id"]
    assert body["delimiter"] is None      # a single column, so nothing to split on
    assert body["has_header"] is True


def test_resniff_file_404s_on_an_unknown_job(client: TestClient) -> None:
    res = client.get("/api/agent-tools/resniff_file/999999")
    assert res.status_code == 404, res.text


def test_get_attempts_is_empty_before_any_repair_has_run(client: TestClient, sandbox: Path) -> None:
    job, _ = _interrupted_dob_job(sandbox)
    res = client.get(
        "/api/agent-tools/get_attempts",
        params={"job_id": job["id"], "issue_key": "validate:dob:null_in_required"},
    )
    assert res.status_code == 200, res.text
    assert res.json() == []


def test_get_attempts_404s_on_an_unknown_job(client: TestClient) -> None:
    res = client.get("/api/agent-tools/get_attempts", params={"job_id": 999999, "issue_key": "x"})
    assert res.status_code == 404, res.text


def test_write_proposal_writes_a_validated_repair_proposal(
    client: TestClient, sandbox: Path, data_dir: Path
) -> None:
    job, field_id = _interrupted_dob_job(sandbox)
    body: dict[str, Any] = {
        "job_id": job["id"],
        "issue_key": "validate:dob:null_in_required",
        "target_type": "mapping",
        "target_id": f"mappings.{field_id}",
        "new_value": "strptime(dob, '%m%d%Y')::DATE",
        "verified": {"rows_total": 15, "rows_pass": 15, "rows_fail": 0},
        "rationale": "Source dates are MMDDYYYY with no separators.",
    }
    res = client.post("/api/agent-tools/write_proposal", json={"task": "repair", "body": body})
    assert res.status_code == 200, res.text
    path = Path(res.json()["path"])
    assert path.exists()
    assert path.parent == data_dir / "proposals" / "repair"

    feed = client.get("/api/feed").json()
    assert any("agent proposed a repair fix" in e["summary"] for e in feed["events"])
