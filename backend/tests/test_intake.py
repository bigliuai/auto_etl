"""Adding files by path (§4): dedupe, folder scans, and the INGEST_ROOTS boundary.

These are the four things the design could only assert on paper — that re-adding is a
no-op, that a folder add is bounded, that the roots hold, and that one bad file does
not take the rest of a folder down with it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core import config
from app.db import connection
from app.services import intake


def _rows() -> list[dict]:
    conn = connection.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM inbox_files ORDER BY id")]
    finally:
        conn.close()


def _events() -> list[dict]:
    conn = connection.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY id")]
    finally:
        conn.close()


# ---------------------------------------------------------------- one file


def test_add_one_file_fingerprints_and_writes_a_sample(csv_file: Path) -> None:
    result = intake.add(str(csv_file))

    assert result["scanned"] == 1
    assert len(result["added"]) == 1

    row = _rows()[0]
    assert row["path"] == str(csv_file)
    assert row["status"] == "fingerprinted"
    assert row["fingerprint_json"] is not None

    # The sample is the agent's only window onto file content (§5).
    sample = Path(row["sample_path"])
    assert sample.exists()
    assert sample.parent == config.SAMPLES_DIR
    assert "claim_id" in sample.read_text()


def test_add_writes_one_feed_event(csv_file: Path, user: dict) -> None:
    intake.add(str(csv_file), user=user)

    events = _events()
    assert len(events) == 1
    assert events[0]["object_type"] == "file"
    assert events[0]["actor"] == "user"
    # Pre-rendered at insert (§3.4) — the frontend never formats.
    assert events[0]["summary"] == "Sajil added acme_claims_0817.csv — comma-delimited, 4 cols"


def test_the_original_is_never_copied_or_moved(csv_file: Path) -> None:
    before = csv_file.read_bytes()
    intake.add(str(csv_file))

    assert csv_file.exists()
    assert csv_file.read_bytes() == before
    # Nothing landed in the managed inbox dir: the row points at the original.
    assert list(config.INBOX_DIR.iterdir()) == []


# ---------------------------------------------------------------- dedupe


def test_re_adding_the_same_file_is_a_no_op(csv_file: Path) -> None:
    first = intake.add(str(csv_file))
    second = intake.add(str(csv_file))

    assert len(second["added"]) == 0
    assert len(second["duplicates"]) == 1
    assert second["duplicates"][0]["existing_file_id"] == first["added"][0]["id"]
    assert len(_rows()) == 1


def test_same_bytes_at_a_second_path_dedupe_to_one_row(sandbox: Path, csv_file: Path) -> None:
    """Global UNIQUE(content_hash): the same data is ingested once, ever."""
    twin = sandbox / "copy_of_claims.csv"
    twin.write_bytes(csv_file.read_bytes())

    intake.add(str(csv_file))
    result = intake.add(str(twin))

    assert len(result["duplicates"]) == 1
    assert len(_rows()) == 1


def test_a_file_edited_in_place_is_a_new_row(csv_file: Path) -> None:
    intake.add(str(csv_file))
    csv_file.write_text("claim_id,member_id,dob,paid_amt\nC009,M900,2001-05-05,9.99\n")

    result = intake.add(str(csv_file))

    assert len(result["added"]) == 1
    assert len(_rows()) == 2


# ---------------------------------------------------------------- folders


def test_add_folder_ingests_every_file(sandbox: Path) -> None:
    for i in range(3):
        (sandbox / f"f{i}.csv").write_text(f"id,v\n{i},x\n")

    result = intake.add(str(sandbox))

    assert result["scanned"] == 3
    assert len(result["added"]) == 3
    assert len(_rows()) == 3


def test_re_adding_a_folder_ingests_only_what_is_new(sandbox: Path) -> None:
    """The ordinary way folder mode gets used: point at it again next week."""
    for i in range(3):
        (sandbox / f"f{i}.csv").write_text(f"id,v\n{i},x\n")
    intake.add(str(sandbox))

    (sandbox / "f3.csv").write_text("id,v\n3,x\n")
    result = intake.add(str(sandbox))

    assert result["scanned"] == 4
    assert len(result["added"]) == 1
    assert len(result["duplicates"]) == 3
    assert len(_rows()) == 4


def test_recursive_is_off_by_default(sandbox: Path) -> None:
    (sandbox / "top.csv").write_text("id,v\n1,x\n")
    nested = sandbox / "2026-08"
    nested.mkdir()
    (nested / "deep.csv").write_text("id,v\n2,y\n")

    assert intake.add(str(sandbox))["scanned"] == 1
    assert intake.add(str(sandbox), recursive=True)["scanned"] == 2


def test_folder_add_is_capped(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SCAN_MAX_FILES", 2)
    for i in range(3):
        (sandbox / f"f{i}.csv").write_text(f"id,v\n{i},x\n")

    with pytest.raises(intake.TooManyFiles):
        intake.add(str(sandbox))

    assert _rows() == []          # all-or-nothing: nothing is half-ingested


def test_one_bad_file_does_not_stop_the_folder(sandbox: Path) -> None:
    (sandbox / "good1.csv").write_text("id,v\n1,x\n")
    (sandbox / "bad.csv").write_text("   \n")
    (sandbox / "good2.csv").write_text("id,v\n2,y\n")

    result = intake.add(str(sandbox))

    assert len(result["added"]) == 2
    assert len(result["rejected"]) == 1
    # The rejected file still gets a row — "we looked at it and could not read it" is
    # an answer the feed has to be able to show.
    assert [r["status"] for r in _rows()].count("rejected") == 1


def test_dotfiles_are_skipped(sandbox: Path) -> None:
    (sandbox / "real.csv").write_text("id,v\n1,x\n")
    (sandbox / ".DS_Store").write_text("junk")

    assert intake.add(str(sandbox))["scanned"] == 1


# ---------------------------------------------------------------- path safety


def test_a_path_outside_the_roots_is_refused(sandbox: Path, tmp_path: Path) -> None:
    outsider = tmp_path / "outside" / "secret.csv"
    outsider.write_text("id,v\n1,x\n")

    with pytest.raises(intake.PathNotAllowed):
        intake.add(str(outsider))


def test_a_symlink_cannot_escape_the_roots(sandbox: Path, tmp_path: Path) -> None:
    """The reason resolve() follows symlinks *before* testing containment: a string
    prefix check passes this and hands out the target's contents."""
    secret = tmp_path / "outside" / "secret.csv"
    secret.write_text("id,v\n1,x\n")
    link = sandbox / "innocent.csv"
    os.symlink(secret, link)

    with pytest.raises(intake.PathNotAllowed):
        intake.add(str(link))


def test_relative_and_traversal_paths_are_refused(sandbox: Path) -> None:
    with pytest.raises(intake.PathNotAllowed):
        intake.add("../../etc/passwd")
    with pytest.raises(intake.PathNotAllowed):
        intake.add(str(sandbox / ".." / "outside"))


def test_missing_path_is_not_found(sandbox: Path) -> None:
    with pytest.raises(intake.PathNotFound):
        intake.add(str(sandbox / "nope.csv"))


# ---------------------------------------------------------------- browsing


def test_list_dir_defaults_to_the_first_root_and_cannot_go_above_it(sandbox: Path) -> None:
    (sandbox / "a.csv").write_text("id,v\n1,x\n")
    (sandbox / "sub").mkdir()

    listing = intake.list_dir(None)

    assert listing["path"] == str(sandbox)
    assert listing["parent"] is None          # at a root: no way up
    assert [d["name"] for d in listing["dirs"]] == ["sub"]
    assert [f["name"] for f in listing["files"]] == ["a.csv"]


def test_list_dir_offers_a_parent_below_the_root(sandbox: Path) -> None:
    sub = sandbox / "sub"
    sub.mkdir()

    assert intake.list_dir(str(sub))["parent"] == str(sandbox)


def test_list_dir_refuses_a_path_outside_the_roots(sandbox: Path, tmp_path: Path) -> None:
    with pytest.raises(intake.PathNotAllowed):
        intake.list_dir(str(tmp_path / "outside"))


# ---------------------------------------------------------------- self-ingestion


def test_the_database_and_its_sidecars_are_never_ingestable(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """app.db-wal changes on every write, so ingesting it inserts a new row on every
    pass — an unbounded loop, not a one-off mistake."""
    monkeypatch.setattr(config, "INGEST_ROOTS", [config.DATA_DIR])
    for name in ("app.db-wal", "app.db-shm"):
        (config.DATA_DIR / name).write_text("sqlite sidecar")

    for name in ("app.db", "app.db-wal", "app.db-shm"):
        with pytest.raises(intake.PathNotAllowed):
            intake.add(str(config.DATA_DIR / name))


def test_samples_are_never_ingestable(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """data/samples holds head copies written by intake itself. Ingesting one makes the
    service feed on its own output."""
    monkeypatch.setattr(config, "INGEST_ROOTS", [config.DATA_DIR])
    head = config.SAMPLES_DIR / "1_head.csv"
    head.write_text("id,v\n1,x\n")

    with pytest.raises(intake.PathNotAllowed):
        intake.add(str(head))


def test_a_recursive_add_of_the_data_root_skips_own_state(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exact shape that produced 18 orphan `_head.db-wal` samples: point at data/
    with recursion on and let it walk into its own working directories."""
    monkeypatch.setattr(config, "INGEST_ROOTS", [config.DATA_DIR])
    (config.DATA_DIR / "app.db-wal").write_text("wal")
    (config.SAMPLES_DIR / "1_head.csv").write_text("id,v\n1,x\n")
    (config.RUNS_DIR / "output.csv").write_text("id,v\n1,x\n")
    (config.INBOX_DIR / "real_vendor_file.csv").write_text("id,v\n1,x\n")

    result = intake.add(str(config.DATA_DIR), recursive=True)

    assert [r["original_filename"] for r in result["added"]] == ["real_vendor_file.csv"]


def test_the_picker_does_not_offer_own_state(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "INGEST_ROOTS", [config.DATA_DIR])

    listing = intake.list_dir(str(config.DATA_DIR))

    assert [f["name"] for f in listing["files"]] == []
    assert "samples" not in [d["name"] for d in listing["dirs"]]


def test_the_default_root_is_the_inbox_not_the_data_tree() -> None:
    """The regression itself: rooting at data/ puts app.db and data/samples in scope."""
    assert config.INGEST_ROOTS == [config.INBOX_DIR]
