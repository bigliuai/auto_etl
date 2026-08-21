"""The HTTP seam between a matched inbox file and the ETL worker."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient


def test_a_matched_file_starts_one_queued_job(
    client: TestClient, csv_file, monkeypatch
) -> None:
    """The client supplies only the inbox id; the server resolves the approved schema.

    Stub the worker launch, not the job service, so this asserts the route's important
    guarantees without making a background DuckDB run race the response assertion.
    """
    from app.api.routes import jobs as jobs_route
    from app.services import intake, schema_service

    # The authenticated `client` fixture registers this first user. Services also use
    # the identity to render audit summaries, so keep the complete shape they expect.
    user = {"id": 1, "email": "sajil@dell.com", "display_name": "Sajil"}
    added = intake.add(str(csv_file), user=user)["added"][0]
    master = schema_service.create_master(
        "claims", "", [{"name": "member_id", "dtype": "VARCHAR", "required": True}], user=user
    )
    master = schema_service.commit_master(master["id"], user=user)
    schema = schema_service.create_input_from_file(added["id"], "acme", master["id"], user=user)
    mapping = schema["mappings"][0]
    schema_service.set_mapping(
        schema["id"], mapping["master_field_id"], {"expression_sql": "member_id"}, user=user
    )
    schema = schema_service.commit_input(schema["id"], user=user)

    started: list[int] = []
    monkeypatch.setattr(jobs_route, "_start", started.append)

    response = client.post("/api/jobs", json={"inbox_file_id": added["id"]})

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["inbox_file_id"] == added["id"]
    assert body["input_schema_id"] == schema["id"]
    assert body["status"] == "queued"
    assert started == [body["id"]]


def test_a_finished_job_sample_can_be_purged_without_losing_history(client: TestClient, csv_file) -> None:
    """Output previews then removes only the generated files, not the job record."""
    from app.etl import engine
    from app.services import intake, job_service, schema_service

    user = {"id": 1, "email": "sajil@dell.com", "display_name": "Sajil"}
    added = intake.add(str(csv_file), user=user)["added"][0]
    master = schema_service.create_master(
        "claims", "", [{"name": "member_id", "dtype": "VARCHAR", "required": True}], user=user
    )
    master = schema_service.commit_master(master["id"], user=user)
    schema = schema_service.create_input_from_file(added["id"], "acme", master["id"], user=user)
    schema_service.set_mapping(
        schema["id"], schema["mappings"][0]["master_field_id"], {"expression_sql": "member_id"}, user=user
    )
    schema = schema_service.commit_input(schema["id"], user=user)
    done = engine.run(job_service.create(schema["id"], inbox_file_id=added["id"], user=user)["id"])

    response = client.get(f"/api/jobs/{done['id']}/sample")

    assert response.status_code == 200, response.text
    assert response.json() == {"headers": ["member_id"], "rows": [["M100"], ["M101"]]}

    removed = client.delete(f"/api/jobs/{done['id']}/output")

    assert removed.status_code == 204, removed.text
    purged = job_service.get(done["id"])
    assert purged["output_purged_at"] is not None
    assert not (Path(purged["output_dir"]) / "output.parquet").exists()
    assert not (Path(purged["output_dir"]) / "sample.csv").exists()
    assert client.get(f"/api/jobs/{done['id']}/sample").status_code == 404
    assert job_service.events(done["id"])[-1]["kind"] == "info"


def test_a_human_mapping_fix_is_saved_only_on_the_interrupted_job(
    client: TestClient, sandbox
) -> None:
    """The repair HTTP surface validates, persists, and leaves the schema untouched."""
    from app.etl import engine
    from app.services import intake, job_service, schema_service

    bad = sandbox / "dates.csv"
    bad.write_text("dob\n03141985\n", encoding="utf-8")
    user = {"id": 1, "email": "sajil@dell.com", "display_name": "Sajil"}
    added = intake.add(str(bad), user=user)["added"][0]
    master = schema_service.create_master(
        "dates", "", [{"name": "dob", "dtype": "DATE", "regex": r"^\d{4}-\d{2}-\d{2}$", "required": True}], user=user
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

    response = client.post(
        f"/api/jobs/{interrupted['id']}/mapping-fix",
        json={"field_name": "dob", "expression_sql": "strptime(dob, '%m%d%Y')::DATE"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["events"][-1]["kind"] == "human_fix"
    assert body["mapping_fix"] == {
        "field_name": "dob",
        "committed_expression_sql": "TRY_CAST(dob AS DATE)::VARCHAR",
        "effective_expression_sql": "strptime(dob, '%m%d%Y')::DATE",
        "dtype": "DATE",
        "required": True,
        "regex": "^\\d{4}-\\d{2}-\\d{2}$",
    }
    original = schema_service.get_input(schema["id"])["mappings"][0]
    assert original["expression_sql"] == "TRY_CAST(dob AS DATE)::VARCHAR"
    assert engine.run(interrupted["id"])["status"] == "finished"
