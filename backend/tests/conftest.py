"""Shared fixtures: temp app.db from schema.sql, seeded users/masters.

Every filesystem root config exposes is rebound per test. They are module constants
read at call time, not import time, so monkeypatching the attribute is enough — and it
means a test run can never touch the developer's real data/ tree.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core import config          # noqa: E402
from app.db import connection, mongo # noqa: E402


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the whole app at a throwaway data tree and apply schema.sql to it."""
    root = tmp_path / "data"
    samples = root / "samples"
    for d in (root, samples, root / "inbox", root / "runs", root / "proposals"):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(config, "DATA_DIR", root)
    monkeypatch.setattr(config, "DB_PATH", root / "app.db")
    monkeypatch.setattr(config, "SAMPLES_DIR", samples)
    monkeypatch.setattr(config, "INBOX_DIR", root / "inbox")
    monkeypatch.setattr(config, "RUNS_DIR", root / "runs")
    monkeypatch.setattr(config, "PROPOSALS_DIR", root / "proposals")

    connection.init_db()
    return root


@pytest.fixture(autouse=True)
def mongo_test_db(monkeypatch: pytest.MonkeyPatch):
    """Point MongoDB at an isolated test database, dropped after the test."""
    test_db_name = f"autoetl_test_{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(config, "MONGO_DB", test_db_name)
    mongo.close()  # reset any cached client/db reference
    mongo.ensure_indexes()
    yield test_db_name
    mongo.get_client().drop_database(test_db_name)
    mongo.close()


@pytest.fixture
def sandbox(tmp_path: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An allowed ingest root to drop test files into, plus an outside/ sibling that
    is deliberately *not* allowed — the negative half of every path-safety test."""
    root = tmp_path / "vendor"
    root.mkdir()
    (tmp_path / "outside").mkdir()
    monkeypatch.setattr(config, "INGEST_ROOTS", [root])
    return root


@pytest.fixture
def user(data_dir: Path) -> dict:
    """A real users row. events.actor_user_id is a live FK, so a made-up id fails —
    which is the point of the constraint."""
    from app.services import auth_service

    return auth_service.register("sajil@dell.com", "hunter2", "Sajil")


@pytest.fixture
def client(data_dir: Path):
    """TestClient signed in as a real user — every intake route requires a session."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    c = TestClient(create_app())
    res = c.post(
        "/api/auth/register",
        json={"email": "sajil@dell.com", "password": "hunter2", "display_name": "Sajil"},
    )
    assert res.status_code == 201, res.text
    return c


@pytest.fixture
def csv_file(sandbox: Path) -> Path:
    p = sandbox / "acme_claims_0817.csv"
    p.write_text(
        "claim_id,member_id,dob,paid_amt\n"
        "C001,M100,1990-01-01,120.50\n"
        "C002,M101,1985-03-14,80.00\n",
        encoding="utf-8",
    )
    return p


@pytest.fixture
def committed_master(data_dir: Path, user: dict) -> dict:
    """A committed `claims_master` — §3.7's example field list, which is also what the
    demo files are shaped to feed. Committed because §3.6 only lets committed masters
    be a mapping target, so a draft one would fail every test that uses it."""
    from app.services import schema_service

    master = schema_service.create_master(
        "claims_master",
        "Canonical claims feed consumed by the warehouse",
        [
            {"name": "member_id", "dtype": "VARCHAR", "regex": r"^[A-Z]\d{3}$", "required": True},
            {"name": "full_name", "dtype": "VARCHAR", "required": False},
            {"name": "dob", "dtype": "DATE", "regex": r"^\d{4}-\d{2}-\d{2}$", "required": True},
            {"name": "claim_amount", "dtype": "DECIMAL(12,2)", "required": True},
            {"name": "plan_code", "dtype": "VARCHAR", "required": False},
        ],
        user=user,
    )
    return schema_service.commit_master(master["id"], user=user)


@pytest.fixture
def added_file(sandbox: Path, csv_file: Path, user: dict) -> dict:
    """One fingerprinted inbox row, added the way the API adds it."""
    from app.services import intake

    return intake.add(str(csv_file), user=user)["added"][0]
