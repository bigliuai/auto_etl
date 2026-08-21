"""Commit gate and the versioning rule (§3.8, §3.10)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services import schema_service


def _draft(added_file: dict, committed_master: dict, user: dict, vendor: str = "acme") -> dict:
    return schema_service.create_input_from_file(
        added_file["id"], vendor, committed_master["id"], user=user
    )


def _map_required(schema: dict, user: dict) -> dict:
    """Satisfy the gate the honest way: a real expression for every required field."""
    expressions = {
        "member_id": "member_id",
        "dob": "TRY_CAST(dob AS DATE)",
        "claim_amount": "TRY_CAST(paid_amt AS DECIMAL(12,2))",
    }
    out = schema
    for mapping in schema["mappings"]:
        expr = expressions.get(mapping["master_field_name"])
        if expr:
            out = schema_service.set_mapping(
                schema["id"], mapping["master_field_id"], {"expression_sql": expr}, user=user
            )
    return out


# ------------------------------------------------------------- master schemas


def test_saving_a_committed_master_reverts_it_to_draft(committed_master: dict, user: dict) -> None:
    """Master schemas have no versioning (unlike §3.8's input schemas), so "edits go
    through a new version" has nowhere to go. Reverting is the honest stand-in: a save
    is not a publish, and the edited shape stays out of use until someone commits it."""
    saved = schema_service.update_master(committed_master["id"], {"name": "renamed"}, user=user)

    assert saved["status"] == "draft"
    assert saved["committed_at"] is None
    assert saved["name"] == "renamed"


def test_a_master_in_use_can_still_be_edited(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """The master worth correcting is the one already in use. Field ids survive the
    edit, so `mappings.master_field_id` keeps pointing where it pointed — which is what
    made the old "refuse while depended on" rule unnecessary."""
    schema = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )
    before = sorted(m["master_field_id"] for m in schema["mappings"])

    edited = schema_service.update_master(
        committed_master["id"],
        {"fields": [
            dict(id=f["id"], name=f["name"], dtype="VARCHAR" if f["name"] == "dob" else f["dtype"],
                 regex=f["regex"], required=bool(f["required"]))
            for f in committed_master["fields"]
        ]},
        user=user,
    )

    # A structural change to a committed master is a save, not a publish (§3.6).
    assert edited["status"] == "draft"
    after = sorted(m["master_field_id"] for m in schema_service.get_input(schema["id"])["mappings"])
    assert after == before


def test_removing_a_field_takes_its_mappings_with_it(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """There is nothing else an expression aimed at a deleted output column could mean.
    It is dropped, and the event says how many — never silently."""
    schema = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )
    member = next(m for m in schema["mappings"] if m["master_field_name"] == "member_id")
    schema_service.set_mapping(
        schema["id"], member["master_field_id"], {"expression_sql": "member_id"}, user=user
    )

    kept = [f for f in committed_master["fields"] if f["name"] != "member_id"]
    edited = schema_service.update_master(
        committed_master["id"],
        {"fields": [dict(id=f["id"], name=f["name"], dtype=f["dtype"], regex=f["regex"],
                         required=bool(f["required"])) for f in kept]},
        user=user,
    )

    assert [f["name"] for f in edited["fields"]] == [f["name"] for f in kept]
    remaining = schema_service.get_input(schema["id"])["mappings"]
    assert "member_id" not in {m["master_field_name"] for m in remaining}


def test_a_new_field_shows_up_unmapped_in_every_schema_targeting_it(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """The grid is a LEFT JOIN from master_fields (§3.10), so an added target field
    appears as an empty row without anything backfilling mapping stubs."""
    schema = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )

    schema_service.update_master(
        committed_master["id"],
        {"fields": [
            *[dict(id=f["id"], name=f["name"], dtype=f["dtype"], regex=f["regex"],
                   required=bool(f["required"])) for f in committed_master["fields"]],
            dict(name="ingested_at", dtype="TIMESTAMP", required=False),
        ]},
        user=user,
    )

    mappings = schema_service.get_input(schema["id"])["mappings"]
    added = next(m for m in mappings if m["master_field_name"] == "ingested_at")
    assert added["expression_sql"] is None


def test_reordering_fields_keeps_their_ids(committed_master: dict, user: dict) -> None:
    """UNIQUE(master_schema_id, ord) collides halfway through a naive reorder, so the
    sync parks every row on a negative ordinal first."""
    reversed_fields = list(reversed(committed_master["fields"]))

    edited = schema_service.update_master(
        committed_master["id"],
        {"fields": [dict(id=f["id"], name=f["name"], dtype=f["dtype"], regex=f["regex"],
                         required=bool(f["required"])) for f in reversed_fields]},
        user=user,
    )

    assert [f["name"] for f in edited["fields"]] == [f["name"] for f in reversed_fields]
    assert [f["ord"] for f in edited["fields"]] == [1, 2, 3, 4, 5]
    assert {f["id"] for f in edited["fields"]} == {f["id"] for f in committed_master["fields"]}


def test_uncommit_puts_a_master_back_without_touching_its_fields(
    committed_master: dict, user: dict
) -> None:
    reverted = schema_service.uncommit_master(committed_master["id"], user=user)

    assert reverted["status"] == "draft"
    assert [f["name"] for f in reverted["fields"]] == [f["name"] for f in committed_master["fields"]]
    # Idempotent: reverting a draft is a no-op, not an error.
    assert schema_service.uncommit_master(committed_master["id"], user=user)["status"] == "draft"


def test_commit_sets_all_three_columns_together(committed_master: dict) -> None:
    """The §3.6 invariant: (status='committed') = (committed_at IS NOT NULL)."""
    assert committed_master["status"] == "committed"
    assert committed_master["committed_at"] is not None
    assert committed_master["committed_by"] is not None


def test_only_one_committed_master_may_hold_a_name(data_dir: Path, committed_master: dict,
                                                   user: dict) -> None:
    """ux_master_name_committed is partial, so a second *draft* named claims_master is
    fine — it is the second commit that has to fail."""
    twin = schema_service.create_master("claims_master", None,
                                        [{"name": "member_id"}], user=user)
    with pytest.raises(schema_service.Invalid):
        schema_service.commit_master(twin["id"], user=user)


def test_a_draft_master_cannot_be_a_target(added_file: dict, user: dict) -> None:
    master = schema_service.create_master("draft_master", None, [{"name": "x"}], user=user)
    with pytest.raises(schema_service.Invalid):
        schema_service.create_input_from_file(added_file["id"], "acme", master["id"], user=user)


# -------------------------------------------------------------- drafting


def test_from_file_prefills_what_the_fingerprint_knows(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """The deterministic half of drafting (§3.8): nothing here is a guess, and none of
    it should need a human or a model to fill in."""
    schema = _draft(added_file, committed_master, user)

    assert schema["file_format"] == "csv"
    assert schema["delimiter"] == ","
    assert schema["ncols"] == 4
    assert schema["has_header"] == 1
    assert schema["structure_fingerprint"].startswith("hdr:")
    assert schema["status"] == "draft"
    assert schema["system_name"] is None          # no identity until commit
    assert schema["source_file_id"] == added_file["id"]

    # The source column vocabulary expressions are written against (§3.9).
    assert [f["name"] for f in schema["fields"]] == [
        "claim_id", "member_id", "dob", "paid_amt"
    ]
    assert json.loads(schema["fields"][0]["sample_values_json"]) == ["C001", "C002"]

    # One stub per master field, so the grid and the gate see a complete row set.
    assert len(schema["mappings"]) == 5
    assert all(m["expression_sql"] is None for m in schema["mappings"])


def test_the_suggested_pattern_generalises_the_date(added_file: dict, committed_master: dict,
                                                    user: dict) -> None:
    """`acme_claims_0817.csv` → `^acme_claims_\\d+\\.csv$`: the digits vary per delivery,
    the rest does not. The extension stays literal on purpose."""
    schema = _draft(added_file, committed_master, user)

    # A list from the start, holding the one rule the draft was born with (§3.8).
    assert schema["filename_patterns"] == [r"^acme_claims_\d+\.csv$"]


def test_sample_values_travel_with_the_columns(added_file: dict, committed_master: dict,
                                               user: dict) -> None:
    """§3.9: three real values are worth more than any type annotation — this is the
    context the draft agent reasons over."""
    schema = _draft(added_file, committed_master, user)
    dob = next(f for f in schema["fields"] if f["name"] == "dob")

    assert json.loads(dob["sample_values_json"]) == ["1990-01-01", "1985-03-14"]


# --------------------------------------------------------------- commit gate


def test_commit_warns_but_allows_unmapped_required_fields(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    schema = _draft(added_file, committed_master, user)

    blocking = schema_service.commit_gate(schema["id"])
    assert {b["name"] for b in blocking} == {"member_id", "dob", "claim_amount"}
    assert "full_name" not in {b["name"] for b in blocking}    # not required

    committed = schema_service.commit_input(schema["id"], user=user)
    assert committed["status"] == "committed"


def test_mapping_the_required_fields_opens_the_gate(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    schema = _map_required(_draft(added_file, committed_master, user), user)

    assert schema_service.commit_gate(schema["id"]) == []
    committed = schema_service.commit_input(schema["id"], user=user)
    assert committed["status"] == "committed"


def test_an_expression_that_does_not_compile_does_not_count(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """§3.10 caches the DuckDB verdict in syntax_ok, and the gate reads it. A required
    field mapped to nonsense is not a mapped field."""
    schema = _draft(added_file, committed_master, user)
    member = next(m for m in schema["mappings"] if m["master_field_name"] == "member_id")

    schema = schema_service.set_mapping(
        schema["id"], member["master_field_id"],
        {"expression_sql": "NO_SUCH_FUNCTION(member_id)"}, user=user
    )
    saved = next(m for m in schema["mappings"] if m["master_field_name"] == "member_id")

    assert saved["syntax_ok"] == 0
    assert "member_id" in {b["name"] for b in schema_service.commit_gate(schema["id"])}


def test_an_empty_required_mapping_still_blocks_the_gate(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """Every required target field needs a valid expression; the editor has no bypass
    for intentionally empty output fields."""
    schema = _map_required(_draft(added_file, committed_master, user), user)
    dob = next(m for m in schema["mappings"] if m["master_field_name"] == "dob")

    schema_service.set_mapping(
        schema["id"], dob["master_field_id"], {"expression_sql": None}, user=user
    )

    assert "dob" in {item["name"] for item in schema_service.commit_gate(schema["id"])}


def test_a_human_edit_flips_the_mapping_to_user_authored(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """§3.10: `source` is what makes the agent-vs-human authorship count meaningful."""
    schema = _draft(added_file, committed_master, user)
    field = schema["mappings"][0]

    schema = schema_service.set_mapping(
        schema["id"], field["master_field_id"], {"expression_sql": "member_id"}, user=user
    )
    saved = next(m for m in schema["mappings"]
                 if m["master_field_id"] == field["master_field_id"])

    assert saved["source"] == "user"
    assert saved["last_edited_by"] == user["id"]


# ---------------------------------------------------------------- versioning


def test_the_first_commit_of_a_lineage_is_v1(added_file: dict, committed_master: dict,
                                             user: dict) -> None:
    schema = _map_required(_draft(added_file, committed_master, user), user)
    committed = schema_service.commit_input(schema["id"], user=user)

    assert committed["version"] == 1
    # §3.8: <vendor>_<master>_<ncols|width>_v<n>, with the redundant _master suffix off.
    assert committed["system_name"] == "acme_claims_4_v1"


def test_recommitting_a_lineage_bumps_and_archives(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """The rule that keeps 'exactly one match' meaningful: two committed rows of one
    lineage would make the matcher a coin flip between versions."""
    from app.services import intake

    first = _map_required(_draft(added_file, committed_master, user), user)
    v1 = schema_service.commit_input(first["id"], user=user)

    # A second delivery of the same feed: same columns, so the same lineage.
    again = sandbox / "acme_claims_0818.csv"
    again.write_text("claim_id,member_id,dob,paid_amt\nC003,M102,1970-07-07,55.25\n")
    file2 = intake.add(str(again), user=user)["added"][0]

    second = _map_required(_draft(file2, committed_master, user), user)
    v2 = schema_service.commit_input(second["id"], user=user)

    assert v2["version"] == 2
    assert v2["system_name"] == "acme_claims_4_v2"
    assert schema_service.get_input(v1["id"])["status"] == "archived"


def test_a_changed_column_set_starts_its_own_lineage(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """§3.8: structure_fingerprint is the third element of the versioning tuple, so a
    vendor that changes its columns gets a new lineage rather than a version bump."""
    from app.services import intake

    first = _map_required(_draft(added_file, committed_master, user), user)
    v1 = schema_service.commit_input(first["id"], user=user)

    changed = sandbox / "acme_claims_0819.csv"
    changed.write_text(
        "claim_id,member_id,dob,paid_amt,status_cd\nC004,M103,1962-11-30,240.75,PAID\n"
    )
    file2 = intake.add(str(changed), user=user)["added"][0]

    second = _map_required(_draft(file2, committed_master, user), user)
    v2 = schema_service.commit_input(second["id"], user=user)

    assert v2["version"] == 1                     # a new lineage, not v2
    assert v2["system_name"] == "acme_claims_5_v1"
    assert schema_service.get_input(v1["id"])["status"] == "committed"   # untouched


def test_a_committed_input_schema_returns_to_draft_when_edited(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    schema = _map_required(_draft(added_file, committed_master, user), user)
    committed = schema_service.commit_input(schema["id"], user=user)
    field = committed["mappings"][0]

    edited = schema_service.set_mapping(
        committed["id"], field["master_field_id"], {"expression_sql": "member_id"}, user=user
    )
    assert edited["status"] == "draft"
    assert edited["committed_at"] is None

    recommitted = schema_service.commit_input(committed["id"], user=user)
    assert recommitted["status"] == "committed"

    renamed = schema_service.update_input(committed["id"], {"vendor": "globex"}, user=user)
    assert renamed["status"] == "draft"


def test_a_schema_with_no_pattern_cannot_commit(added_file: dict, committed_master: dict,
                                                user: dict) -> None:
    """Both remaining factors could agree and it would still never match, so committing
    it would put a row in the candidate scan that can only ever waste time."""
    schema = _map_required(_draft(added_file, committed_master, user), user)
    schema_service.update_input(schema["id"], {"filename_patterns": []}, user=user)

    with pytest.raises(schema_service.Invalid):
        schema_service.commit_input(schema["id"], user=user)


# ------------------------------------------------------ annotation vs structure


def test_description_edits_return_an_in_use_master_to_draft(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """§3.7's descriptions are the draft agent's highest-signal context, and a master
    worth improving them on is precisely one that already has input schemas mapping
    into it. Nothing executing reads them, so nothing can break."""
    schema_service.create_input_from_file(added_file["id"], "acme", committed_master["id"], user=user)

    annotated = schema_service.update_master(
        committed_master["id"],
        {
            "description": "Claims, as the warehouse wants them",
            "fields": [
                dict(
                    id=f["id"],
                    name=f["name"], dtype=f["dtype"], regex=f["regex"], required=bool(f["required"]),
                    description=f"what {f['name']} means", example_value=f["example_value"],
                )
                for f in committed_master["fields"]
            ],
        },
        user=user,
    )

    # Every save, including annotations, reopens the review cycle.
    assert annotated["status"] == "draft"
    assert annotated["description"] == "Claims, as the warehouse wants them"
    assert annotated["fields"][0]["description"] == f"what {annotated['fields'][0]['name']} means"


def test_an_annotation_edit_keeps_the_field_ids_its_mappings_point_at(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """The reason annotation updates in place instead of delete-and-reinsert: mapping
    rows reference master_fields.id, and a new id set would orphan every one of them
    (or fail outright on RESTRICT)."""
    schema = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )
    before = sorted(m["master_field_id"] for m in schema["mappings"])

    schema_service.update_master(
        committed_master["id"],
        {"fields": [
            dict(id=f["id"], name=f["name"], dtype=f["dtype"], regex=f["regex"], required=bool(f["required"]),
                 description="reworded", example_value=f["example_value"])
            for f in committed_master["fields"]
        ]},
        user=user,
    )

    after = sorted(m["master_field_id"] for m in schema_service.get_input(schema["id"])["mappings"])
    assert after == before


def test_an_edit_that_keeps_a_field_keeps_the_expression_aimed_at_it(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """The invariant behind the whole id-preserving sync. Written as a check on the
    *expression*, not on ids: SQLite reuses rowids once a table empties, so a
    delete-and-reinsert can return the same numbers while having destroyed the rows
    they named — which is exactly the bug that hid behind an id-only assertion."""
    schema = schema_service.create_input_from_file(
        added_file["id"], "acme", committed_master["id"], user=user
    )
    dob = next(m for m in schema["mappings"] if m["master_field_name"] == "dob")
    schema_service.set_mapping(
        schema["id"], dob["master_field_id"],
        {"expression_sql": "TRY_CAST(dob AS DATE)"}, user=user,
    )

    schema_service.update_master(
        committed_master["id"],
        {"fields": [
            dict(id=f["id"], name=f["name"], dtype=f["dtype"], regex=f["regex"],
                 required=bool(f["required"]), description="reworded")
            for f in reversed(committed_master["fields"])
        ]},
        user=user,
    )

    after = schema_service.get_input(schema["id"])["mappings"]
    survivor = next(m for m in after if m["master_field_name"] == "dob")
    assert survivor["expression_sql"] == "TRY_CAST(dob AS DATE)"


def test_a_draft_of_a_second_delivery_previews_v2_before_it_commits(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """The Studio's name preview is built from this. A draft stores `version` = 1 until
    commit runs the versioning rule, so previewing the stored value promised
    `acme_claims_4_v1` and then committed `acme_claims_4_v2`."""
    from app.services import intake

    first = _map_required(_draft(added_file, committed_master, user), user)
    schema_service.commit_input(first["id"], user=user)

    again = sandbox / "acme_claims_0818.csv"
    again.write_text("claim_id,member_id,dob,paid_amt\nC003,M102,1970-07-07,55.25\n")
    file2 = intake.add(str(again), user=user)["added"][0]
    second = _draft(file2, committed_master, user)

    draft = schema_service.get_input(second["id"])
    assert draft["version"] == 1                  # what the row actually stores
    assert draft["projected_version"] == 2        # what commit will give it

    committed = schema_service.commit_input(_map_required(second, user)["id"], user=user)
    assert committed["system_name"] == "acme_claims_4_v2"
    assert committed["projected_version"] == committed["version"] == 2


def test_a_first_of_its_lineage_previews_v1(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    assert schema_service.get_input(
        _draft(added_file, committed_master, user)["id"]
    )["projected_version"] == 1


def test_the_previewed_name_is_the_name_commit_assigns(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """`projected_system_name` and `system_name` come off the same composer.

    The Studio used to build the preview itself, from vendor, master and column count —
    and had no copy of the shape token, so every non-comma feed previewed a name commit
    then overwrote. A pipe extract is the case that catches it: comma and fixed-width
    both carry an empty token and agree by accident.
    """
    from app.services import intake

    piped = sandbox / "acme_claims_0819.txt"
    piped.write_text("claim_id|member_id|dob|paid_amt\nC004|M103|1978-11-30|340.75\n")
    file2 = intake.add(str(piped), user=user)["added"][0]

    draft = _map_required(_draft(file2, committed_master, user), user)
    previewed = draft["projected_system_name"]

    assert previewed == "acme_claims_4_pipe_v1"
    assert schema_service.commit_input(draft["id"], user=user)["system_name"] == previewed


def test_a_draft_with_no_output_master_previews_no_name(
    added_file: dict, user: dict
) -> None:
    """The lineage is incomplete without a master, so there is no name to promise."""
    draft = schema_service.create_input_from_file(added_file["id"], "acme", None, user=user)
    assert draft["projected_system_name"] is None


def test_a_changed_delimiter_starts_its_own_lineage(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """Two extracts of one vendor with identical headers but different separators are
    two feeds, not two versions of one.

    They used to hash the same — the structure fingerprint covered column names and
    nothing else — so committing the pipe schema archived the comma schema, and every
    subsequent CSV delivery found no committed match and went to triage. Neither schema
    can ever claim the other's files, so there was nothing for archiving to protect.
    """
    from app.services import intake

    comma = _map_required(_draft(added_file, committed_master, user), user)
    v1 = schema_service.commit_input(comma["id"], user=user)

    piped = sandbox / "acme_claims_0819.txt"
    piped.write_text("claim_id|member_id|dob|paid_amt\nC004|M103|1978-11-30|340.75\n")
    file2 = intake.add(str(piped), user=user)["added"][0]

    second = _map_required(_draft(file2, committed_master, user), user)
    assert second["structure_fingerprint"] != v1["structure_fingerprint"]

    v1_of_pipes = schema_service.commit_input(second["id"], user=user)

    assert v1_of_pipes["version"] == 1                                  # its own lineage
    assert schema_service.get_input(v1["id"])["status"] == "committed"  # not archived

    # Both are `acme`, `claims`, 4 columns, v1 — the shape token is the only thing
    # keeping their identities apart, and system_name is UNIQUE.
    assert v1["system_name"] == "acme_claims_4_v1"
    assert v1_of_pipes["system_name"] == "acme_claims_4_pipe_v1"


# ------------------------------------------------- filename patterns, plural (§3.8)


def _inbox_row(file_id: int) -> dict:
    from app.db import connection

    conn = connection.connect()
    try:
        return dict(conn.execute("SELECT * FROM inbox_files WHERE id = ?", (file_id,)).fetchone())
    finally:
        conn.close()


def _renamed_delivery(sandbox: Path, user: dict, name: str) -> dict:
    """The same feed under a new naming convention: identical columns, identical
    delimiter, a filename the committed pattern does not recognise."""
    from app.services import intake

    path = sandbox / name
    path.write_text("claim_id,member_id,dob,paid_amt\nC006,M105,1983-02-19,410.00\n")
    return intake.add(str(path), user=user)["added"][0]


def test_a_renamed_delivery_matches_nothing_until_it_is_attached(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """Structure and format agree; only the name does not. Zero candidates, not two —
    nobody claims it, which is what puts it in the drafting queue rather than triage."""
    from app.db import connection
    from app.services import fingerprint

    schema_service.commit_input(_map_required(_draft(added_file, committed_master, user), user)["id"], user=user)
    renamed = _renamed_delivery(sandbox, user, "acme_claims_2026-08-21.csv")

    with connection.transaction() as conn:
        match, candidates = schema_service.find_match(
            conn, renamed["original_filename"], json.loads(renamed["fingerprint_json"])
        )
    assert match is None and candidates == []
    assert fingerprint.structure_fingerprint(json.loads(renamed["fingerprint_json"])) is not None


def test_attaching_teaches_the_schema_the_new_naming(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """The point of the whole feature: one correction, and every later delivery under
    the new convention lands on its own."""
    from app.db import connection

    committed = schema_service.commit_input(
        _map_required(_draft(added_file, committed_master, user), user)["id"], user=user
    )
    renamed = _renamed_delivery(sandbox, user, "acme_claims_2026-08-21.csv")
    suggestion = schema_service.suggest_filename_pattern(renamed["original_filename"])

    schema = schema_service.attach_file(
        renamed["id"], committed["id"], add_pattern=suggestion, user=user
    )

    assert schema["filename_patterns"] == [r"^acme_claims_\d+\.csv$", suggestion]
    # Both conventions still claim their own files — the old rule is not replaced.
    with connection.transaction() as conn:
        for name in ("acme_claims_0817.csv", "acme_claims_2026-09-01.csv"):
            fp = {"ext": "csv", "delimiter": ",", "ncols": 4, "has_header": True,
                  "row_width": None, "encoding": "utf-8",
                  "header_hash": json.loads(renamed["fingerprint_json"])["header_hash"],
                  "first_row_len": 30}
            match, _ = schema_service.find_match(conn, name, fp)
            assert match is not None and match["id"] == committed["id"], name


def test_attaching_does_not_send_the_schema_back_to_draft(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """A pattern changes which files a schema claims, never how one is read. Reverting
    would un-claim every file it already handles, which is the opposite of the ask."""
    committed = schema_service.commit_input(
        _map_required(_draft(added_file, committed_master, user), user)["id"], user=user
    )
    renamed = _renamed_delivery(sandbox, user, "acme_claims_2026-08-21.csv")

    schema = schema_service.attach_file(
        renamed["id"], committed["id"],
        add_pattern=schema_service.suggest_filename_pattern(renamed["original_filename"]),
        user=user,
    )

    assert schema["status"] == "committed"
    assert schema["system_name"] == "acme_claims_4_v1"
    assert schema["version"] == 1


def test_attaching_records_the_human_as_the_match_method(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """§3.5 reserves `human` for exactly this, and the distinction is the audit trail's:
    a regex agreed, or a person decided."""
    from app.services import intake

    committed = schema_service.commit_input(
        _map_required(_draft(added_file, committed_master, user), user)["id"], user=user
    )
    renamed = _renamed_delivery(sandbox, user, "acme_claims_2026-08-21.csv")

    schema_service.attach_file(renamed["id"], committed["id"], user=user)
    after = _inbox_row(renamed["id"])

    assert after["status"] == "matched"
    assert after["match_method"] == "human"
    assert after["input_schema_id"] == committed["id"]


def test_a_file_that_does_not_fit_cannot_be_attached(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """A human may correct a name. Nobody may declare that a pipe-delimited file is
    readable by a comma schema — the structural evidence still rules."""
    from app.services import intake

    committed = schema_service.commit_input(
        _map_required(_draft(added_file, committed_master, user), user)["id"], user=user
    )
    piped = sandbox / "acme_claims_0820.txt"
    piped.write_text("claim_id|member_id|dob|paid_amt\nC007|M106|1995-09-08|64.30\n")
    file2 = intake.add(str(piped), user=user)["added"][0]

    with pytest.raises(schema_service.Invalid, match="structure"):
        schema_service.attach_file(file2["id"], committed["id"], user=user)


def test_a_pattern_that_would_not_claim_its_own_file_is_refused(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    committed = schema_service.commit_input(
        _map_required(_draft(added_file, committed_master, user), user)["id"], user=user
    )
    renamed = _renamed_delivery(sandbox, user, "acme_claims_2026-08-21.csv")

    with pytest.raises(schema_service.Invalid, match="does not match"):
        schema_service.attach_file(
            renamed["id"], committed["id"], add_pattern=r"^nothing_like_it\.csv$", user=user
        )


def test_a_new_pattern_sweeps_up_everything_already_waiting(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """Two deliveries arrive under the new convention before anyone notices. Correcting
    one should not leave the other sitting in the queue."""
    from app.services import intake

    committed = schema_service.commit_input(
        _map_required(_draft(added_file, committed_master, user), user)["id"], user=user
    )
    first = _renamed_delivery(sandbox, user, "acme_claims_2026-08-21.csv")
    second = sandbox / "acme_claims_2026-09-01.csv"
    second.write_text("claim_id,member_id,dob,paid_amt\nC008,M107,1971-04-04,12.00\n")
    waiting = intake.add(str(second), user=user)["added"][0]
    assert waiting["match_method"] == "none"

    schema_service.attach_file(
        first["id"], committed["id"],
        add_pattern=schema_service.suggest_filename_pattern(first["original_filename"]),
        user=user,
    )

    swept = _inbox_row(waiting["id"])
    assert swept["status"] == "matched"
    assert swept["match_method"] == "pattern+structure"    # the rule claimed it, not a human


def test_a_pattern_only_save_leaves_a_committed_schema_committed(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """The Studio sends its whole metadata form on every save, so a pattern edit arrives
    alongside vendor, delimiter, encoding and the rest at their current values. Only a
    value that actually moved may send a committed schema back to draft — otherwise
    teaching a schema one more filename costs a revert and a re-commit, and un-claims
    every file it already handles in between.
    """
    schema = _map_required(_draft(added_file, committed_master, user), user)
    committed = schema_service.commit_input(schema["id"], user=user)

    whole_form = {
        "vendor": committed["vendor"],
        "master_schema_id": committed["master_schema_id"],
        "file_format": committed["file_format"],
        "delimiter": committed["delimiter"],
        "has_header": committed["has_header"],
        "skip_rows": committed["skip_rows"],
        "encoding": committed["encoding"],
        "ncols": committed["ncols"],
        "filename_patterns": [r"^acme_claims_\d+\-\d+\-\d+\.csv$"],
    }
    after = schema_service.update_input(committed["id"], whole_form, user=user)

    assert after["status"] == "committed"
    assert after["filename_patterns"] == [r"^acme_claims_\d+\-\d+\-\d+\.csv$"]
    assert after["system_name"] == committed["system_name"]


def test_a_real_metadata_change_still_reverts_to_draft(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """The other half of the same rule: `delimiter` changes how every row is read, so
    the schema goes back for review even though the edit looks small."""
    schema = _map_required(_draft(added_file, committed_master, user), user)
    committed = schema_service.commit_input(schema["id"], user=user)

    after = schema_service.update_input(committed["id"], {"delimiter": "|"}, user=user)

    assert after["status"] == "draft"


def test_a_committed_schema_cannot_have_its_last_pattern_removed(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """Commit refuses a schema with no filename pattern. An edit has to refuse it too,
    or a live schema ends up claiming nothing with no sign of why."""
    schema = _map_required(_draft(added_file, committed_master, user), user)
    committed = schema_service.commit_input(schema["id"], user=user)

    with pytest.raises(schema_service.Invalid, match="at least one filename pattern"):
        schema_service.update_input(committed["id"], {"filename_patterns": []}, user=user)

    assert schema_service.get_input(committed["id"])["filename_patterns"] != []
