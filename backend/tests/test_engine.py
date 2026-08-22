"""The ETL engine (§4): IMPORT → PRECONDITION → MAP → VALIDATE → EXPORT.

These run the real DuckDB path against real files on disk. There is no value in a
mocked pipeline here — every bug this code can have (a delimiter read wrong, an
expression that binds but does not evaluate, a regex that passes on NULL) only exists
once actual bytes are involved.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.etl import engine
from app.models.enums import JobStatus, Step
from app.services import job_service, schema_service

EXPRESSIONS = {
    "member_id": "member_id",
    "dob": "TRY_CAST(dob AS DATE)::VARCHAR",
    "claim_amount": "TRY_CAST(paid_amt AS DECIMAL(12,2))",
}


def _committed_schema(added_file: dict, committed_master: dict, user: dict, **patch) -> dict:
    """A schema mapped well enough to satisfy the commit gate and then committed —
    the only state from which a job may be created."""
    schema = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )
    for mapping in schema["mappings"]:
        expression = EXPRESSIONS.get(mapping["master_field_name"])
        if expression:
            schema_service.set_mapping(
                schema["id"], mapping["master_field_id"],
                {"expression_sql": expression}, user=user,
            )
    if patch:
        schema_service.update_input(schema["id"], patch, user=user)
    return schema_service.commit_input(schema["id"], user=user)


def _run(schema: dict, added_file: dict, user: dict) -> dict:
    job = job_service.create(schema["id"], inbox_file_id=added_file["id"], user=user)
    return engine.run(job["id"])


def test_a_file_becomes_a_parquet(added_file: dict, committed_master: dict, user: dict) -> None:
    """The whole product in one assertion: point at a file, get typed columns out."""
    schema = _committed_schema(added_file, committed_master, user)

    done = _run(schema, added_file, user)

    assert done["status"] == JobStatus.FINISHED.value
    assert (done["rows_in"], done["rows_kept"], done["rows_out"]) == (2, 2, 2)

    output = Path(done["output_dir"]) / "output.parquet"
    assert output.exists()
    assert (Path(done["output_dir"]) / "sample.csv").exists()

    import duckdb

    rows = duckdb.connect(":memory:").execute(
        f"SELECT * FROM read_parquet('{output}') ORDER BY member_id"
    ).fetchall()
    assert rows[0][0] == "M100"


def test_the_output_carries_every_master_column_in_order(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """Unmapped optional fields export as NULL rather than vanishing: the output shape
    is the master schema's, not this vendor's, or every consumer would need to know
    which vendor a file came from."""
    schema = _committed_schema(added_file, committed_master, user)

    done = _run(schema, added_file, user)

    import duckdb

    con = duckdb.connect(":memory:")
    output = Path(done["output_dir"]) / "output.parquet"
    names = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{output}')").fetchall()]
    assert names == ["member_id", "full_name", "dob", "claim_amount", "plan_code"]
    assert con.execute(
        f"SELECT COUNT(*) FROM read_parquet('{output}') WHERE full_name IS NOT NULL"
    ).fetchone()[0] == 0


def test_the_timeline_reads_as_the_run_happened(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """§3.12's timeline is rendered straight from these rows in `seq` order, so the
    sequence itself is the feature."""
    schema = _committed_schema(added_file, committed_master, user)

    done = _run(schema, added_file, user)
    events = job_service.events(done["id"])

    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert [(e["kind"], e["step"]) for e in events] == [
        ("step_start", "import"), ("step_ok", "import"),
        ("step_start", "precondition"), ("step_ok", "precondition"),
        ("step_start", "map"), ("step_ok", "map"),
        ("step_start", "validate"), ("step_ok", "validate"),
        ("step_start", "export"), ("step_ok", "export"),
    ]
    assert "2 rows" in events[1]["message"]


def test_a_precondition_filters_rows_and_says_so(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """Three counters, not two: `rows_in` and `rows_out` differing is only explicable
    with the number in between."""
    schema = _committed_schema(
        added_file, committed_master, user,
        precondition_sql="TRY_CAST(paid_amt AS DECIMAL(12,2)) > 100",
    )

    done = _run(schema, added_file, user)

    assert (done["rows_in"], done["rows_kept"], done["rows_out"]) == (2, 1, 1)
    kept = next(e for e in job_service.events(done["id"])
                if e["step"] == "precondition" and e["kind"] == "step_ok")
    assert "1 rows retained" in kept["message"]


def test_a_failing_regex_interrupts_with_the_evidence(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """VALIDATE's whole reason to exist: the mapping bound and ran, and still produced
    the wrong thing. The offending values travel with the event because that is what
    `fix_issue` reasons over (§3.13)."""
    bad = sandbox / "acme_claims_0818.csv"
    bad.write_text("claim_id,member_id,dob,paid_amt\nC003,M102,03141985,55.25\n")
    from app.services import intake
    bad_row = intake.add(str(bad), user=user)["added"][0]

    schema = _committed_schema(added_file, committed_master, user)
    job = job_service.create(schema["id"], inbox_file_id=bad_row["id"], user=user)
    done = engine.run(job["id"])

    assert done["status"] == JobStatus.INTERRUPTED.value
    assert done["current_step"] == Step.VALIDATE.value
    assert done["current_field"] == "dob"

    error = next(e for e in job_service.events(done["id"]) if e["kind"] == "error")
    import json
    payload = json.loads(error["payload_json"])

    # `TRY_CAST('03141985' AS DATE)` yields NULL rather than a badly-formatted date, so
    # the issue is a required column full of nulls — a different fix from a regex
    # mismatch, and therefore a different issue key and a different retry budget.
    assert payload["issue_key"] == "validate:dob:null_in_required"
    assert payload["rows_failed"] == 1
    assert payload["offending"] == ["NULL"]
    assert payload["expression_sql"] == EXPRESSIONS["dob"]


def test_a_wrong_delimiter_fails_at_import_not_halfway_through(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """The sabotaged-demo-file shape (§2.3): metadata says comma, the file is tabs. It
    has to fail at IMPORT, where the error names the delimiter, rather than as a strange
    mapping result three steps later."""
    schema = _committed_schema(added_file, committed_master, user)
    tabbed = sandbox / "acme_claims_0819.csv"
    tabbed.write_text("claim_id\tmember_id\tdob\tpaid_amt\nC004\tM103\t1990-01-01\t10.00\n")

    job = job_service.create(schema["id"], input_path=str(tabbed), user=user)
    done = engine.run(job["id"])

    assert done["status"] == JobStatus.INTERRUPTED.value
    assert done["current_step"] == Step.IMPORT.value
    error = next(e for e in job_service.events(done["id"]) if e["kind"] == "error")
    assert "import:" in __import__("json").loads(error["payload_json"])["issue_key"]


def test_a_draft_schema_cannot_run(added_file: dict, committed_master: dict, user: dict) -> None:
    """Checked at creation, not discovered by the engine: a draft is by definition still
    being argued about."""
    draft = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )

    with pytest.raises(job_service.JobError, match="only a committed schema"):
        job_service.create(draft["id"], inbox_file_id=added_file["id"], user=user)


def test_resume_re_enters_at_the_step_that_failed(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """`current_step` is persisted so a resumed job does not redo the import it already
    completed — which is the difference between a two-second retry and a full re-read."""
    bad = sandbox / "acme_claims_0820.csv"
    bad.write_text("claim_id,member_id,dob,paid_amt\nC005,M104,03141985,55.25\n")
    from app.services import intake
    bad_row = intake.add(str(bad), user=user)["added"][0]

    schema = _committed_schema(added_file, committed_master, user)
    job = job_service.create(schema["id"], inbox_file_id=bad_row["id"], user=user)
    interrupted = engine.run(job["id"])
    assert interrupted["current_step"] == Step.VALIDATE.value

    # The repair belongs to this run, not the committed input schema. The next file
    # starts from the original mapping and needs its own reviewed fix if it needs one.
    from app.services import overrides

    overrides.apply_mapping_fix(
        job["id"], "dob", "strptime(dob, '%m%d%Y')::DATE::VARCHAR", user=user,
    )
    committed_dob = next(
        mapping for mapping in schema_service.get_input(schema["id"])["mappings"]
        if mapping["master_field_name"] == "dob"
    )
    assert committed_dob["expression_sql"] == EXPRESSIONS["dob"]

    resumed = engine.run(job["id"])

    assert resumed["status"] == JobStatus.FINISHED.value
    steps_run = [e["step"] for e in job_service.events(job["id"])
                 if e["kind"] == "step_start"]
    assert steps_run.count("import") == 1        # not re-read
    assert steps_run.count("precondition") == 1  # nor re-filtered
    # MAP re-runs even though VALIDATE is what failed: the fix was a mapping, so the
    # table VALIDATE reads has to be rebuilt before re-checking it means anything.
    assert steps_run.count("map") == 2
    assert steps_run.count("validate") == 2


def test_the_parquet_carries_the_master_schemas_declared_types(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """A master schema exists so every vendor's output has one shape. That has to
    include the *types*: without an explicit cast the parquet's types are whatever each
    expression happened to return — a bare NULL types as INTEGER, and a DECIMAL cast
    landed as FLOAT — so two vendors feeding one master produced incompatible files.
    """
    schema = _committed_schema(added_file, committed_master, user)

    done = _run(schema, added_file, user)

    import duckdb

    output = Path(done["output_dir"]) / "output.parquet"
    types = {
        r[0]: r[1] for r in duckdb.connect(":memory:")
        .execute(f"DESCRIBE SELECT * FROM read_parquet('{output}')").fetchall()
    }
    assert types == {
        "member_id": "VARCHAR",
        "full_name": "VARCHAR",        # unmapped, and still VARCHAR rather than INTEGER
        "dob": "DATE",
        "claim_amount": "DECIMAL(12,2)",
        "plan_code": "VARCHAR",
    }


def test_a_value_the_declared_type_cannot_hold_fails_at_map(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """The counterpart: a strict cast means a mapping that returns nonsense for a typed
    column is caught where the field can be named, rather than surfacing at VALIDATE as
    a mysteriously empty required column."""
    schema = _committed_schema(added_file, committed_master, user)
    for mapping in schema_service.get_input(schema["id"])["mappings"]:
        if mapping["master_field_name"] == "claim_amount":
            schema_service.set_mapping(
                schema["id"], mapping["master_field_id"],
                {"expression_sql": "'not a number'"}, user=user,
            )
    schema = schema_service.commit_input(schema["id"], user=user)

    done = _run(schema, added_file, user)

    assert done["status"] == JobStatus.INTERRUPTED.value
    assert done["current_step"] == Step.MAP.value
    assert done["current_field"] == "claim_amount"


def test_a_fixed_width_file_imports_by_its_widths(tmp_path: Path) -> None:
    """IMPORT on the layout that has no delimiter at all (§3.9): read whole lines, then
    slice them by the cumulative widths.

    Untested until now, and broken the whole time — reading whole lines asked DuckDB
    for `delim='\\x00'`, which is four characters to it, not one byte, so it refused the
    read and every fixed-width import failed on the first step. The records here carry
    the two things that make a whole-line read more than `delim=''`: a comma, which any
    sniff would split on, and a leading quote, which is a field opener unless quoting is
    turned off too.
    """
    import duckdb

    from app.etl import importer

    path = tmp_path / "legacy.dat"
    path.write_text(
        'M100      "BUD" SMITH   \n'
        "M101      O'HARA, ANNE  \n",
        encoding="utf-8",
    )
    schema = {
        "file_format": "fixed",
        "delimiter": None,
        "quote_char": None,
        "has_header": False,
        "skip_rows": 0,
        "encoding": "utf-8",
        "row_width": 25,
        "ncols": 2,
        "fields": [
            {"ord": 1, "name": "member_nbr", "width": 10},
            {"ord": 2, "name": "full_name", "width": 15},
        ],
    }

    con = duckdb.connect(":memory:")
    rows = importer.run(con, path, schema)

    assert rows == 2
    assert con.execute(f"SELECT * FROM {importer.SOURCE_TABLE}").fetchall() == [
        ("M100", '"BUD" SMITH'),
        ("M101", "O'HARA, ANNE"),
    ]
