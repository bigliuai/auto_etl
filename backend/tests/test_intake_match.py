"""Three-factor matching: filename pattern, structure, AND format must all agree."""

from __future__ import annotations

from pathlib import Path

from app.services import intake, schema_service

REQUIRED = {
    "member_id": "member_id",
    "dob": "TRY_CAST(dob AS DATE)",
    "claim_amount": "TRY_CAST(paid_amt AS DECIMAL(12,2))",
}


def _commit_schema(
    file_row: dict,
    master: dict,
    user: dict,
    *,
    vendor: str = "acme",
    pattern: str | None = None,
) -> dict:
    """Draft from a file, satisfy the gate, commit. The matcher only ever sees the
    result of this — a draft is invisible to it by design."""
    schema = schema_service.create_input_from_file(file_row["id"], vendor, master["id"], user=user)
    if pattern is not None:
        schema = schema_service.update_input(schema["id"], {"filename_pattern": pattern}, user=user)
    for mapping in schema["mappings"]:
        expr = REQUIRED.get(mapping["master_field_name"])
        if expr:
            schema_service.set_mapping(
                schema["id"], mapping["master_field_id"], {"expression_sql": expr}, user=user
            )
    return schema_service.commit_input(schema["id"], user=user)


def intake_status(file_id: int) -> tuple[str, str | None]:
    """(status, match_method) straight from the row — what the Schemas page filters on."""
    from app.db import connection

    conn = connection.connect()
    try:
        row = conn.execute(
            "SELECT status, match_method FROM inbox_files WHERE id = ?", (file_id,)
        ).fetchone()
    finally:
        conn.close()
    return row["status"], row["match_method"]


def _write(sandbox: Path, name: str, text: str) -> Path:
    path = sandbox / name
    path.write_text(text, encoding="utf-8")
    return path


CLAIMS = "claim_id,member_id,dob,paid_amt\nC003,M102,1970-07-07,55.25\n"


def test_a_committed_schema_claims_a_matching_file(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    schema = _commit_schema(added_file, committed_master, user)

    added = intake.add(str(_write(sandbox, "acme_claims_0818.csv", CLAIMS)), user=user)["added"][0]

    assert added["status"] == "matched"
    assert added["input_schema_id"] == schema["id"]
    assert added["match_method"] == "pattern+structure"
    # §3.5: deterministic matches are not probabilistic, and "100%" would overclaim.
    assert added["match_confidence"] is None


def test_the_filename_alone_is_not_enough(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """The check that makes matching trustworthy: the vendor kept the naming
    convention and changed the columns underneath it."""
    _commit_schema(added_file, committed_master, user)

    changed = "claim_id,member_id,dob,paid_amt,status_cd\nC004,M103,1962-11-30,240.75,PAID\n"
    added = intake.add(str(_write(sandbox, "acme_claims_0819.csv", changed)), user=user)["added"][0]

    assert added["status"] == "fingerprinted"
    assert added["match_method"] == "none"
    assert added["input_schema_id"] is None


def test_the_structure_alone_is_not_enough(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """Identical columns from a different feed. Without the naming factor every
    four-column claims extract in the building would match this schema."""
    _commit_schema(added_file, committed_master, user)

    added = intake.add(str(_write(sandbox, "globex_claims_0819.csv", CLAIMS)), user=user)["added"][0]

    assert added["status"] == "fingerprinted"
    assert added["match_method"] == "none"


def test_a_parquet_does_not_match_a_csv_schema(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """The third factor, and the reason it exists: parquet and CSV of the same feed
    share a header hash, so with a loose enough pattern the other two factors both
    agree — and IMPORT would then hand a binary file to read_csv."""
    import duckdb

    _commit_schema(added_file, committed_master, user, pattern=r"^acme_claims_\d+\..*$")

    parquet = sandbox / "acme_claims_0820.parquet"
    con = duckdb.connect(":memory:")
    con.execute(
        f"COPY (SELECT 'C005' AS claim_id, 'M104' AS member_id, "
        f"'1998-02-19' AS dob, '15.00' AS paid_amt) TO '{parquet}' (FORMAT PARQUET)"
    )
    con.close()

    added = intake.add(str(parquet), user=user)["added"][0]

    assert added["status"] == "fingerprinted"
    assert added["match_method"] == "none"

    # ...while the same loosened pattern still matches an actual CSV, which is what
    # proves the format was the only factor that disagreed above.
    csv_added = intake.add(str(_write(sandbox, "acme_claims_0821.csv", CLAIMS)), user=user)["added"][0]
    assert csv_added["status"] == "matched"


def test_a_headerless_file_can_never_match(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """No header means no structure_fingerprint, and §4 requires every factor to
    agree — so it goes to triage rather than matching on a filename alone."""
    _commit_schema(added_file, committed_master, user, pattern=r"^acme_claims_\d+\.csv$")

    headerless = "1001,2026-01-05,45.10\n1002,2026-01-06,88.00\n1003,2026-01-07,12.75\n"
    added = intake.add(str(_write(sandbox, "acme_claims_0822.csv", headerless)), user=user)["added"][0]

    assert added["fingerprint_json"] is not None      # it was read fine
    assert added["status"] == "fingerprinted"
    assert added["match_method"] == "none"


def test_two_schemas_claiming_one_file_is_a_non_match(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """Ambiguity resolves to nobody. Picking the lower id would be arbitrary, and the
    file would silently run against a schema no one chose."""
    _commit_schema(added_file, committed_master, user, vendor="acme")
    _commit_schema(added_file, committed_master, user, vendor="globex")

    added = intake.add(str(_write(sandbox, "acme_claims_0823.csv", CLAIMS)), user=user)["added"][0]

    assert added["status"] == "fingerprinted"
    assert added["match_method"] == "none"


def test_a_draft_schema_is_invisible_to_the_matcher(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """§3.8: `committed` is what makes a schema live. A half-finished draft matching
    files would run jobs against expressions nobody approved."""
    schema_service.create_input_from_file(added_file["id"], "acme", committed_master["id"], user=user)

    added = intake.add(str(_write(sandbox, "acme_claims_0824.csv", CLAIMS)), user=user)["added"][0]

    assert added["status"] == "fingerprinted"
    assert added["match_method"] == "none"


def test_the_match_is_written_as_its_own_feed_event(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """§2.1 renders a match as a card of its own, and §3.14 keeps a `matched` verb for
    exactly this — so the feed can say what happened without re-deriving it."""
    from app.services import event_service

    schema = _commit_schema(added_file, committed_master, user)
    intake.add(str(_write(sandbox, "acme_claims_0825.csv", CLAIMS)), user=user)

    matched = [e for e in event_service.recent(limit=20) if e["verb"] == "matched"]

    assert matched[0]["summary"] == f"acme_claims_0825.csv matched {schema['system_name']}"
    assert matched[0]["actor"] == "system"


def test_committing_a_schema_claims_the_files_that_were_waiting(
    added_file: dict, committed_master: dict, user: dict
) -> None:
    """The file a schema was drafted from was fingerprinted before that schema existed,
    so the matcher had already passed on it. Without a re-match on commit it sits in
    "waiting for a schema" forever, directly beneath the schema built from it."""
    from app.services import schema_service as svc

    assert intake_status(added_file["id"]) == ("fingerprinted", "none")

    schema = _commit_schema(added_file, committed_master, user)

    assert intake_status(added_file["id"]) == ("matched", "pattern+structure")
    assert svc.get_input(schema["id"])["status"] == "committed"


def test_a_commit_does_not_re_decide_a_matched_file(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """`matched` is an answer, not a state to revisit — a later commit moving files
    between schemas would change what a queued job is about to run."""
    first = _commit_schema(added_file, committed_master, user)
    claimed = intake.add(str(_write(sandbox, "acme_claims_0827.csv", CLAIMS)), user=user)["added"][0]
    assert claimed["status"] == "matched"

    _commit_schema(added_file, committed_master, user, vendor="globex")

    assert intake_status(claimed["id"]) == ("matched", "pattern+structure")
    from app.services import schema_service as svc

    conn = svc.connection.connect()
    try:
        row = conn.execute(
            "SELECT input_schema_id FROM inbox_files WHERE id = ?", (claimed["id"],)
        ).fetchone()
    finally:
        conn.close()
    assert row["input_schema_id"] == first["id"]


def test_re_adding_a_matched_file_stays_a_duplicate(
    sandbox: Path, added_file: dict, committed_master: dict, user: dict
) -> None:
    """The dedupe guard runs before the matcher, so a re-add costs one hash and no
    schema scan — and cannot produce a second match event for one file."""
    _commit_schema(added_file, committed_master, user)
    path = _write(sandbox, "acme_claims_0826.csv", CLAIMS)

    first = intake.add(str(path), user=user)
    second = intake.add(str(path), user=user)

    assert first["added"][0]["status"] == "matched"
    assert second["added"] == []
    assert second["duplicates"][0]["existing_file_id"] == first["added"][0]["id"]
