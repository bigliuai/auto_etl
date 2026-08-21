"""Create data/app.db from backend/app/db/schema.sql (idempotent)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core import config  # noqa: E402
from backend.app.db import connection  # noqa: E402


def main() -> None:
    config.ensure_dirs()
    path = connection.init_db()

    with connection.read() as conn:
        tables = [
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]

    print(f"✔ {path}")
    print(f"  tables: {', '.join(tables)}")


if __name__ == "__main__":
    main()
