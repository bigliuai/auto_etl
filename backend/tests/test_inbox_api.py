"""The intake HTTP surface (§4): /fs/list, /inbox/add, /feed."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def test_every_intake_route_requires_a_session(data_dir: Path) -> None:
    anon = TestClient(create_app())

    assert anon.get("/api/fs/list").status_code == 401
    assert anon.post("/api/inbox/add", json={"path": "/tmp"}).status_code == 401
    assert anon.get("/api/feed").status_code == 401
    assert anon.get("/api/inbox/files").status_code == 401


def test_fs_list_browses_the_server_filesystem(client: TestClient, sandbox: Path) -> None:
    (sandbox / "a.csv").write_text("id,v\n1,x\n")
    (sandbox / "sub").mkdir()

    body = client.get("/api/fs/list").json()

    assert body["path"] == str(sandbox)
    assert body["parent"] is None
    assert body["roots"] == [str(sandbox)]
    assert [d["name"] for d in body["dirs"]] == ["sub"]
    assert [f["name"] for f in body["files"]] == ["a.csv"]
    assert body["files"][0]["size_bytes"] > 0


def test_fs_list_outside_the_roots_is_403(client: TestClient, sandbox: Path, tmp_path: Path) -> None:
    res = client.get("/api/fs/list", params={"path": str(tmp_path / "outside")})

    assert res.status_code == 403
    assert "ingest roots" in res.json()["detail"]


def test_add_returns_the_fingerprinted_row(client: TestClient, csv_file: Path) -> None:
    res = client.post("/api/inbox/add", json={"path": str(csv_file)})

    assert res.status_code == 201
    body = res.json()
    assert body["scanned"] == 1
    assert body["duplicates"] == []

    added = body["added"][0]
    assert added["original_filename"] == "acme_claims_0817.csv"
    assert added["status"] == "fingerprinted"
    assert added["fingerprint"]["delimiter"] == ","
    assert added["fingerprint"]["ncols"] == 4
    assert added["fingerprint"]["has_header"] is True


def test_add_twice_reports_a_duplicate_rather_than_failing(client: TestClient, csv_file: Path) -> None:
    first = client.post("/api/inbox/add", json={"path": str(csv_file)}).json()
    second = client.post("/api/inbox/add", json={"path": str(csv_file)})

    assert second.status_code == 201          # a no-op, not an error
    body = second.json()
    assert body["added"] == []
    assert body["duplicates"][0]["existing_file_id"] == first["added"][0]["id"]


def test_add_missing_path_is_404_and_outside_is_403(client: TestClient, sandbox: Path, tmp_path: Path) -> None:
    missing = client.post("/api/inbox/add", json={"path": str(sandbox / "nope.csv")})
    outside = client.post("/api/inbox/add", json={"path": str(tmp_path / "outside")})

    assert missing.status_code == 404
    assert outside.status_code == 403


def test_add_populates_the_feed(client: TestClient, csv_file: Path) -> None:
    client.post("/api/inbox/add", json={"path": str(csv_file)})

    body = client.get("/api/feed").json()

    # register wrote nothing yet (audit middleware lands with its own slice), so the
    # only card is the file.
    summaries = [e["summary"] for e in body["events"]]
    assert "Sajil added acme_claims_0817.csv — comma-delimited, 4 cols" in summaries
    assert body["events"][0]["object_type"] == "file"
    assert body["next_before_id"] is None      # short page means the end


def test_feed_paginates_on_a_keyset_cursor(client: TestClient, sandbox: Path) -> None:
    for i in range(5):
        p = sandbox / f"f{i}.csv"
        p.write_text(f"id,v\n{i},x\n")
        client.post("/api/inbox/add", json={"path": str(p)})

    page1 = client.get("/api/feed", params={"limit": 2}).json()
    assert len(page1["events"]) == 2
    assert page1["next_before_id"] == page1["events"][-1]["id"]

    page2 = client.get("/api/feed", params={"limit": 2, "before_id": page1["next_before_id"]}).json()
    ids1 = {e["id"] for e in page1["events"]}
    ids2 = {e["id"] for e in page2["events"]}
    assert not (ids1 & ids2)                   # no row shown twice


def test_inbox_files_lists_what_was_added(client: TestClient, csv_file: Path) -> None:
    client.post("/api/inbox/add", json={"path": str(csv_file)})

    files = client.get("/api/inbox/files").json()

    assert len(files) == 1
    assert files[0]["path"] == str(csv_file)

