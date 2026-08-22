"""The schema REST surface (§4): CRUD, the gate, commit, and /mappings/check."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

MASTER = {
    "name": "claims_master",
    "description": "Canonical claims feed",
    "fields": [
        {"name": "member_id", "dtype": "VARCHAR", "required": True},
        {"name": "dob", "dtype": "DATE", "required": True},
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


def _draft(client: TestClient, csv_file: Path) -> dict:
    master = _committed_master(client)
    file_row = _added_file(client, csv_file)
    res = client.post(
        "/api/schemas/input/from-file",
        json={"file_id": file_row["id"], "vendor": "Acme", "master_schema_id": master["id"]},
    )
    assert res.status_code == 201, res.text
    return res.json()


def test_removing_an_inbox_file_keeps_its_schema_and_source_file(
    client: TestClient, csv_file: Path
) -> None:
    master = _committed_master(client)
    file_row = _added_file(client, csv_file)
    drafted = client.post(
        "/api/schemas/input/from-file",
        json={"file_id": file_row["id"], "vendor": "Acme", "master_schema_id": master["id"]},
    ).json()
    sample = Path(file_row["sample_path"])
    assert csv_file.exists()
    assert sample.exists()

    removed = client.delete(f"/api/inbox/files/{file_row['id']}")
    assert removed.status_code == 204, removed.text
    assert csv_file.exists()                     # never remove a user's source file
    assert not sample.exists()                   # only the app-generated sample is removed
    assert client.get(f"/api/schemas/input/{drafted['id']}").json()["source_file_id"] is None
    assert client.get(f"/api/schemas/master/{master['id']}").status_code == 200
    assert all(item["id"] != file_row["id"] for item in client.get("/api/inbox/files").json())


def test_an_input_draft_can_be_created_before_its_output_master(
    client: TestClient, csv_file: Path
) -> None:
    """A file can be inspected and its source shape saved before a target exists.

    The draft is intentionally not commit-ready: choosing a committed master later
    creates its mapping rows.
    """
    file_row = _added_file(client, csv_file)
    drafted = client.post(
        "/api/schemas/input/from-file",
        json={"file_id": file_row["id"], "vendor": "Acme"},
    )
    assert drafted.status_code == 201, drafted.text
    schema = drafted.json()
    assert schema["status"] == "draft"
    assert schema["master_schema_id"] is None
    assert schema["master_schema_name"] is None
    assert schema["mappings"] == []
    source = next(item for item in client.get("/api/inbox/files").json() if item["id"] == file_row["id"])
    assert source["status"] == "drafting"
    assert source["match_method"] == "human"
    assert source["input_schema_id"] == schema["id"]

    refused = client.post(f"/api/schemas/input/{schema['id']}/commit")
    assert refused.status_code == 400
    assert "output master" in refused.json()["detail"]

    master = _committed_master(client)
    selected = client.patch(
        f"/api/schemas/input/{schema['id']}",
        json={"master_schema_id": master["id"]},
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["master_schema_id"] == master["id"]
    assert {mapping["master_field_name"] for mapping in selected.json()["mappings"]} == {
        "member_id", "dob", "plan_code"
    }


def test_the_schema_routes_require_a_session(data_dir: Path) -> None:
    """Same rule as intake: these read and write the filesystem-derived record of what
    is on this machine."""
    from app.main import create_app

    anon = TestClient(create_app())

    assert anon.get("/api/schemas/master").status_code == 401
    assert anon.post("/api/schemas/master", json=MASTER).status_code == 401


def test_a_master_commits_and_a_later_save_reverts_it(client: TestClient) -> None:
    master = client.post("/api/schemas/master", json=MASTER).json()
    assert master["status"] == "draft"

    committed = client.post(f"/api/schemas/master/{master['id']}/commit")
    assert committed.status_code == 200
    assert committed.json()["status"] == "committed"

    # Nothing maps into it yet, so an edit is allowed — and lands as a draft.
    edited = client.patch(f"/api/schemas/master/{master['id']}", json={"name": "renamed"})
    assert edited.status_code == 200
    assert edited.json()["status"] == "draft"
    assert edited.json()["committed_at"] is None


def test_a_depended_on_master_can_be_edited_but_not_deleted(
    client: TestClient, csv_file: Path
) -> None:
    """Editing is safe — field ids survive the sync. Deleting is not: nothing sensible
    is left of an input schema whose target format no longer exists, and
    `input_schemas.master_schema_id` is ON DELETE RESTRICT."""
    schema = _draft(client, csv_file)
    master_id = schema["master_schema_id"]

    edited = client.patch(f"/api/schemas/master/{master_id}", json={"name": "renamed"})
    assert edited.status_code == 200
    assert edited.json()["status"] == "draft"          # a save, not a publish

    # 409, not 400: the request is fine, the resource's state forbids it.
    refused = client.delete(f"/api/schemas/master/{master_id}")
    assert refused.status_code == 409
    assert "map into" in refused.json()["detail"]


def test_the_master_reports_what_depends_on_it(client: TestClient, csv_file: Path) -> None:
    """What the list's ✎ reads to decide whether it can do anything."""
    schema = _draft(client, csv_file)
    master = client.get(f"/api/schemas/master/{schema['master_schema_id']}").json()

    assert master["dependent_input_schemas"] == 1

    client.delete(f"/api/schemas/input/{schema['id']}")
    after = client.get(f"/api/schemas/master/{schema['master_schema_id']}").json()
    assert after["dependent_input_schemas"] == 0


def test_field_descriptions_round_trip(client: TestClient) -> None:
    """§3.7: the description is the highest-signal context the draft agent gets when
    guessing which input column belongs here, so it has to survive a save."""
    master = client.post("/api/schemas/master", json={
        "name": "claims_master",
        "fields": [
            {"name": "dob", "dtype": "DATE", "required": True,
             "description": "Patient date of birth, ISO-8601", "example_value": "1985-03-14"},
        ],
    }).json()

    assert master["fields"][0]["description"] == "Patient date of birth, ISO-8601"

    edited = client.patch(f"/api/schemas/master/{master['id']}", json={
        "fields": [
            {"name": "dob", "dtype": "DATE", "required": True,
             "description": "Date of birth as the vendor sends it", "example_value": "1985-03-14"},
        ],
    }).json()
    assert edited["fields"][0]["description"] == "Date of birth as the vendor sends it"


def test_a_master_description_can_be_cleared(client: TestClient) -> None:
    """The editor sends null for an empty optional text field; PATCH must retain that
    intent rather than treating it like an omitted key."""
    master = client.post("/api/schemas/master", json=MASTER).json()

    cleared = client.patch(
        f"/api/schemas/master/{master['id']}", json={"description": None}
    )

    assert cleared.status_code == 200
    assert cleared.json()["description"] is None
    assert client.get(f"/api/schemas/master/{master['id']}").json()["description"] is None


def test_master_field_ids_must_belong_to_the_master(client: TestClient) -> None:
    """Reject a stale editor payload before its deletion phase can affect mappings."""
    first = client.post("/api/schemas/master", json=MASTER).json()
    second = client.post("/api/schemas/master", json={
        "name": "other_master",
        "fields": [{"name": "other", "dtype": "VARCHAR"}],
    }).json()

    refused = client.patch(
        f"/api/schemas/master/{first['id']}",
        json={
            "fields": [{
                "id": second["fields"][0]["id"],
                "name": "member_id",
                "dtype": "VARCHAR",
                "required": True,
            }],
        },
    )

    assert refused.status_code == 400
    assert "do not belong" in refused.json()["detail"]


def test_drafting_from_a_file_returns_the_whole_schema(client: TestClient, csv_file: Path) -> None:
    schema = _draft(client, csv_file)

    assert schema["vendor"] == "acme"                  # slugged on the way in
    assert schema["file_format"] == "csv"
    assert schema["delimiter"] == ","
    assert schema["status"] == "draft"
    assert [f["name"] for f in schema["fields"]] == [
        "claim_id", "member_id", "dob", "paid_amt"
    ]
    assert [m["master_field_name"] for m in schema["mappings"]] == [
        "member_id", "dob", "plan_code"
    ]


def test_the_gate_endpoint_reports_commit_warnings(client: TestClient, csv_file: Path) -> None:
    """Required mapping gaps remain visible, but do not prevent publishing."""
    schema = _draft(client, csv_file)

    gate = client.get(f"/api/schemas/input/{schema['id']}/gate").json()
    assert gate["can_commit"] is True
    assert {b["name"] for b in gate["blocking"]} == {"member_id", "dob"}

    committed = client.post(f"/api/schemas/input/{schema['id']}/commit")
    assert committed.status_code == 200
    assert committed.json()["status"] == "committed"


def test_saving_mappings_opens_the_gate_and_commit_names_the_schema(
    client: TestClient, csv_file: Path
) -> None:
    schema = _draft(client, csv_file)
    by_name = {m["master_field_name"]: m["master_field_id"] for m in schema["mappings"]}

    for field, expression in (("member_id", "member_id"), ("dob", "TRY_CAST(dob AS DATE)")):
        res = client.put(
            f"/api/schemas/input/{schema['id']}/mappings/{by_name[field]}",
            json={"expression_sql": expression},
        )
        assert res.status_code == 200, res.text

    assert client.get(f"/api/schemas/input/{schema['id']}/gate").json()["can_commit"] is True

    committed = client.post(f"/api/schemas/input/{schema['id']}/commit").json()
    assert committed["status"] == "committed"
    assert committed["version"] == 1
    assert committed["system_name"] == "acme_claims_4_v1"


def test_check_reports_a_broken_expression_without_storing_it(
    client: TestClient, csv_file: Path
) -> None:
    schema = _draft(client, csv_file)

    bad = client.post(
        "/api/mappings/check",
        json={"expression": "UPPER(membr_id)", "input_schema_id": schema["id"]},
    ).json()
    assert bad["ok"] is False
    assert "membr_id" in bad["error"]

    good = client.post(
        "/api/mappings/check",
        json={"expression": "UPPER(member_id)", "input_schema_id": schema["id"]},
    ).json()
    assert good["ok"] is True
    # The sample file is attached to the schema, so a check is also a row-1 preview.
    assert good["preview"] == "M100"

    unchanged = client.get(f"/api/schemas/input/{schema['id']}").json()
    assert all(m["expression_sql"] is None for m in unchanged["mappings"])


def test_a_bad_precondition_is_refused_at_edit_time(client: TestClient, csv_file: Path) -> None:
    schema = _draft(client, csv_file)

    refused = client.patch(
        f"/api/schemas/input/{schema['id']}",
        json={"precondition_sql": "paid_amt >"},
    )
    assert refused.status_code == 400
    assert "precondition" in refused.json()["detail"]

    accepted = client.patch(
        f"/api/schemas/input/{schema['id']}",
        json={"precondition_sql": "TRY_CAST(paid_amt AS DECIMAL(12,2)) > 0"},
    )
    assert accepted.status_code == 200


def test_source_columns_can_be_edited(client: TestClient, csv_file: Path) -> None:
    schema = _draft(client, csv_file)

    edited = client.patch(
        f"/api/schemas/input/{schema['id']}",
        json={
            "fields": [
                {
                    "id": field["id"],
                    "name": "claim_number" if field["name"] == "claim_id" else field["name"],
                    "dtype_guess": "VARCHAR",
                    "width": field["width"],
                }
                for field in schema["fields"]
            ]
        },
    )

    assert edited.status_code == 200, edited.text
    assert edited.json()["status"] == "draft"
    assert "claim_number" in {field["name"] for field in edited.json()["fields"]}


def test_an_unknown_schema_is_a_404(client: TestClient) -> None:
    assert client.get("/api/schemas/input/999").status_code == 404
    assert client.get("/api/schemas/master/999").status_code == 404


def test_a_matched_file_carries_its_schema_on_the_inbox_row(
    client: TestClient, sandbox: Path, csv_file: Path
) -> None:
    """The end of the slice, seen from the API: commit a schema, add the next delivery,
    and the inbox row says which schema claimed it."""
    schema = _draft(client, csv_file)
    by_name = {m["master_field_name"]: m["master_field_id"] for m in schema["mappings"]}
    for field, expression in (("member_id", "member_id"), ("dob", "TRY_CAST(dob AS DATE)")):
        client.put(
            f"/api/schemas/input/{schema['id']}/mappings/{by_name[field]}",
            json={"expression_sql": expression},
        )
    client.post(f"/api/schemas/input/{schema['id']}/commit")

    nxt = sandbox / "acme_claims_0818.csv"
    nxt.write_text("claim_id,member_id,dob,paid_amt\nC003,M102,1970-07-07,55.25\n")
    added = client.post("/api/inbox/add", json={"path": str(nxt)}).json()["added"][0]

    assert added["status"] == "matched"
    assert added["input_schema_id"] == schema["id"]
    assert added["match_method"] == "pattern+structure"
    assert added["match_confidence"] is None


def test_a_draft_master_can_be_edited_and_deleted(client: TestClient) -> None:
    """What the list's ✎ and 🗑 do. `fields` replaces the whole list and the server
    renumbers `ord`, so a reorder is a list operation rather than index arithmetic."""
    master = client.post("/api/schemas/master", json=MASTER).json()

    edited = client.patch(
        f"/api/schemas/master/{master['id']}",
        json={
            "description": "reordered",
            "fields": [
                {"name": "dob", "dtype": "DATE", "required": True},
                {"name": "member_id", "dtype": "VARCHAR", "required": True},
            ],
        },
    )
    assert edited.status_code == 200
    assert [(f["ord"], f["name"]) for f in edited.json()["fields"]] == [(1, "dob"), (2, "member_id")]

    assert client.delete(f"/api/schemas/master/{master['id']}").status_code == 204
    assert client.get(f"/api/schemas/master/{master['id']}").status_code == 404


def test_a_committed_input_schema_returns_to_draft_when_edited(
    client: TestClient, csv_file: Path
) -> None:
    """Input schemas now use the same review flow as masters: save an edit, review the
    draft, then commit it again."""
    schema = _draft(client, csv_file)
    by_name = {m["master_field_name"]: m["master_field_id"] for m in schema["mappings"]}
    for field, expression in (("member_id", "member_id"), ("dob", "TRY_CAST(dob AS DATE)")):
        client.put(
            f"/api/schemas/input/{schema['id']}/mappings/{by_name[field]}",
            json={"expression_sql": expression},
        )
    client.post(f"/api/schemas/input/{schema['id']}/commit")

    edited = client.patch(f"/api/schemas/input/{schema['id']}", json={"vendor": "globex"})
    assert edited.status_code == 200
    assert edited.json()["status"] == "draft"
    assert edited.json()["committed_at"] is None

    recommitted = client.post(f"/api/schemas/input/{schema['id']}/commit")
    assert recommitted.status_code == 200
    assert recommitted.json()["status"] == "committed"

    # The master is editable, but not removable while this input schema maps into it.
    assert client.delete(f"/api/schemas/master/{schema['master_schema_id']}").status_code == 409


def test_a_deleted_draft_takes_its_mappings_with_it(client: TestClient, csv_file: Path) -> None:
    """mappings and input_fields are ON DELETE CASCADE (§3.9, §3.10) — deleting a draft
    must not leave rows pointing at a schema that is gone."""
    schema = _draft(client, csv_file)

    assert client.delete(f"/api/schemas/input/{schema['id']}").status_code == 204
    assert client.get(f"/api/schemas/input/{schema['id']}").status_code == 404
    source = next(item for item in client.get("/api/inbox/files").json() if item["id"] == schema["source_file_id"])
    assert source["status"] == "fingerprinted"
    assert source["match_method"] == "none"
    assert source["input_schema_id"] is None

    from app.db import connection

    conn = connection.connect()
    try:
        orphans = conn.execute(
            "SELECT (SELECT COUNT(*) FROM mappings WHERE input_schema_id = ?) AS m, "
            "(SELECT COUNT(*) FROM input_fields WHERE input_schema_id = ?) AS f",
            (schema["id"], schema["id"]),
        ).fetchone()
    finally:
        conn.close()
    assert (orphans["m"], orphans["f"]) == (0, 0)


def test_a_field_added_to_a_master_appears_in_schemas_already_targeting_it(
    client: TestClient, csv_file: Path
) -> None:
    """Regression: the grid LEFT JOINs from master_fields, so a field added after an
    input schema was drafted arrives as an all-NULL mapping row. Rendering that must
    not 500 — it is an ordinary unmapped field."""
    schema = _draft(client, csv_file)
    master = client.get(f"/api/schemas/master/{schema['master_schema_id']}").json()

    edited = client.patch(f"/api/schemas/master/{master['id']}", json={
        "fields": [
            *[{"id": f["id"], "name": f["name"], "dtype": f["dtype"],
               "regex": f["regex"], "required": f["required"]} for f in master["fields"]],
            {"name": "ingested_at", "dtype": "TIMESTAMP", "required": False,
             "description": "When this row entered the warehouse"},
        ],
    })
    assert edited.status_code == 200

    reloaded = client.get(f"/api/schemas/input/{schema['id']}")
    assert reloaded.status_code == 200

    added = next(m for m in reloaded.json()["mappings"] if m["master_field_name"] == "ingested_at")
    assert added["id"] is None
    assert added["expression_sql"] is None
    assert added["source"] == "agent"
    assert added["required"] is False


def test_a_master_field_can_be_renamed_retyped_and_reordered_in_one_save(
    client: TestClient, csv_file: Path
) -> None:
    """Everything the editor can do, on a master an input schema maps into — the case
    that used to be refused outright."""
    schema = _draft(client, csv_file)
    master = client.get(f"/api/schemas/master/{schema['master_schema_id']}").json()
    before = {f["name"]: f["id"] for f in master["fields"]}

    edited = client.patch(f"/api/schemas/master/{master['id']}", json={
        "fields": [
            {"id": f["id"], "name": "date_of_birth" if f["name"] == "dob" else f["name"],
             "dtype": "VARCHAR" if f["name"] == "dob" else f["dtype"],
             "regex": f["regex"], "required": f["required"]}
            for f in reversed(master["fields"])
        ],
    }).json()

    assert [f["ord"] for f in edited["fields"]] == [1, 2, 3]
    assert [f["name"] for f in edited["fields"]][0] == "plan_code"      # reversed
    renamed = next(f for f in edited["fields"] if f["name"] == "date_of_birth")
    assert renamed["id"] == before["dob"]                               # same row
    assert renamed["dtype"] == "VARCHAR"

    # The assertion that actually matters, and the one an id-losing save fails: a
    # mapping written before the edit still points at its target afterwards. Checking
    # ids alone is not enough — SQLite reuses rowids once a table empties, so a
    # delete-and-reinsert can hand back the very numbers it destroyed.
    assert client.get(f"/api/schemas/input/{schema['id']}").json()["mappings"]
    assert [m["master_field_name"] for m in
            client.get(f"/api/schemas/input/{schema['id']}").json()["mappings"]] == [
        "plan_code", "date_of_birth", "member_id"]


# ------------------------------------------------- attaching a renamed delivery (§3.5)


def _renamed(client: TestClient, sandbox: Path, name: str) -> dict:
    """The same feed under a naming convention the committed pattern does not know."""
    path = sandbox / name
    path.write_text("claim_id,member_id,dob,paid_amt\nC006,M105,1983-02-19,410.00\n")
    return _added_file(client, path)


def test_the_file_list_carries_what_the_attach_dialog_needs(
    client: TestClient, sandbox: Path, csv_file: Path
) -> None:
    """Regression: both of these are derived server-side and were declared on the model
    but never passed by `from_row`, so every file serialized them as null. The dialog
    filters schemas on `structure_fingerprint`, so a null there meant it offered nothing
    and told the user no schema could read the file — while one could."""
    _added_file(client, csv_file)

    row = client.get("/api/inbox/files").json()[0]

    assert row["structure_fingerprint"] is not None
    assert row["structure_fingerprint"].startswith("hdr:")
    assert row["suggested_filename_pattern"] == r"^acme_claims_\d+\.csv$"


def test_a_renamed_file_attaches_to_the_schema_that_reads_its_shape(
    client: TestClient, sandbox: Path, csv_file: Path
) -> None:
    schema = _draft(client, csv_file)
    committed = client.post(f"/api/schemas/input/{schema['id']}/commit").json()
    renamed = _renamed(client, sandbox, "acme_claims_2026-08-21.csv")

    # What the dialog does: offer schemas whose structure matches this file's.
    assert renamed["structure_fingerprint"] == committed["structure_fingerprint"]

    res = client.post(
        f"/api/inbox/files/{renamed['id']}/attach",
        json={"input_schema_id": committed["id"],
              "add_pattern": renamed["suggested_filename_pattern"]},
    )

    assert res.status_code == 200, res.text
    after = res.json()
    assert after["filename_patterns"] == [
        r"^acme_claims_\d+\.csv$", r"^acme_claims_\d+\-\d+\-\d+\.csv$",
    ]
    assert after["status"] == "committed"

    file_row = next(f for f in client.get("/api/inbox/files").json() if f["id"] == renamed["id"])
    assert file_row["match_method"] == "human"
    assert file_row["input_schema_id"] == committed["id"]


def test_attaching_a_file_that_does_not_fit_is_refused(
    client: TestClient, sandbox: Path, csv_file: Path
) -> None:
    schema = _draft(client, csv_file)
    committed = client.post(f"/api/schemas/input/{schema['id']}/commit").json()
    piped = sandbox / "acme_claims_0820.txt"
    piped.write_text("claim_id|member_id|dob|paid_amt\nC007|M106|1995-09-08|64.30\n")
    other = _added_file(client, piped)

    res = client.post(
        f"/api/inbox/files/{other['id']}/attach",
        json={"input_schema_id": committed["id"]},
    )

    assert res.status_code == 400, res.text
    assert "structure" in res.json()["detail"]


def test_a_vendor_header_is_mappable_without_being_an_identifier(
    client: TestClient, sandbox: Path
) -> None:
    """The reported failure, from the outside. Real header cells have spaces in them,
    so §3.9 stores `Member Nbr` as `member_nbr` and the expressions are written against
    that. The check read the drafted sample with the names in its own header row, so
    every one of those expressions came back `Referenced column "member_nbr" not found
    in FROM clause`: a red ✗ on each grid cell, the mapped fields still listed by the
    gate as outstanding, and a precondition over the same names refused with a 400.
    """
    vendor = sandbox / "acme_claims_0901.csv"
    vendor.write_text(
        "Member Nbr,Date of Birth,Plan Cd\nM100,1990-01-01,GOLD\n", encoding="utf-8"
    )
    schema = _draft(client, vendor)
    assert [f["name"] for f in schema["fields"]] == ["member_nbr", "date_of_birth", "plan_cd"]
    by_name = {m["master_field_name"]: m["master_field_id"] for m in schema["mappings"]}

    checked = client.post(
        "/api/mappings/check",
        json={"expression": "UPPER(member_nbr)", "input_schema_id": schema["id"]},
    ).json()
    assert checked["ok"] is True, checked["error"]
    assert checked["preview"] == "M100"

    saved = client.put(
        f"/api/schemas/input/{schema['id']}/mappings/{by_name['member_id']}",
        json={"expression_sql": "member_nbr"},
    )
    assert saved.status_code == 200, saved.text
    mapping = next(
        m for m in saved.json()["mappings"] if m["master_field_name"] == "member_id"
    )
    assert mapping["syntax_ok"] is True

    gate = client.get(f"/api/schemas/input/{schema['id']}/gate").json()
    assert "member_id" not in {b["name"] for b in gate["blocking"]}

    patched = client.patch(
        f"/api/schemas/input/{schema['id']}", json={"precondition_sql": "plan_cd <> 'VOID'"}
    )
    assert patched.status_code == 200, patched.text
