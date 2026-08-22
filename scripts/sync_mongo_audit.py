"""Backfill SQLite audit events into local MongoDB Community Edition."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.db import connection, mongo_audit  # noqa: E402


def main() -> None:
    health = mongo_audit.status()
    if health.get("status") != "ok":
        raise SystemExit(f"MongoDB is not ready: {health}")

    with connection.read() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM events ORDER BY id")]
    mirrored = sum(mongo_audit.mirror_event(row) for row in rows)
    print(f"PASS mirrored={mirrored} mongodb={mongo_audit.status()}")


if __name__ == "__main__":
    main()
