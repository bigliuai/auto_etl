"""Clear application data while keeping user accounts and active sessions.

`make reset` deletes app.db outright, which also deletes your login — after it, the only
account that exists is whatever seed_demo.py recreates. This is the version to run when
you want a clean system to demo into without deleting registered accounts or logging the
current browser session out.

Source files under data/inbox are also kept. They are not app state: they are the vendor
files this system was pointed at, and re-adding them is how you replay a demo. What goes
is everything the app derived from them — the rows, the samples, the run outputs.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core import config  # noqa: E402
from backend.app.db import connection  # noqa: E402

# Not derived state: someone chose these. The autonomy dial joins the accounts for the
# same reason they are here — `make reset-data` is meant to be safe to run mid-demo, and
# a reset that quietly puts autopilot back to review-first changes what the next file
# does without saying so. (Deleting the row is survivable — services/autonomy re-seeds
# it on the next read — which is exactly what would make the change hard to notice.)
KEEP = ("users", "sessions", "default_settings")

# Derived state, all of it reproducible from the source files plus a re-run.
CLEAR_DIRS = ("samples", "runs", "proposals")


def _clear_order(conn, tables: set[str]) -> list[str]:
    """Return every target table in child-first foreign-key order.

    This is discovered from SQLite rather than maintained as a hand-written list, so a
    new application table is automatically cleared by `make reset-data`.
    """
    children: dict[str, set[str]] = {table: set() for table in tables}
    for table in tables:
        for foreign_key in conn.execute(f'PRAGMA foreign_key_list("{table}")'):
            parent = foreign_key[2]
            # CASCADE and SET NULL relationships can safely be deleted in either
            # order. Only RESTRICT/NO ACTION force the child to go first; ignoring the
            # safe edges also avoids treating the inbox↔input-schema SET NULL pair as
            # an impossible cycle.
            if parent in tables and foreign_key[6] in {"RESTRICT", "NO ACTION"}:
                children[parent].add(table)

    ordered: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(table: str) -> None:
        if table in visited:
            return
        if table in visiting:
            # The current schema has no FK cycles. Keeping this explicit makes a future
            # cycle fail loudly instead of silently deleting in an unsafe order.
            raise RuntimeError(f"foreign-key cycle includes {table}")
        visiting.add(table)
        for child in sorted(children[table]):
            visit(child)
        visiting.remove(table)
        visited.add(table)
        ordered.append(table)

    for table in sorted(tables):
        visit(table)
    return ordered


def main() -> None:
    config.ensure_dirs()
    connection.init_db()

    conn = connection.connect()
    try:
        present = {
            r["name"]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        clear_order = _clear_order(conn, present - set(KEEP))
        cleared: list[str] = []
        conn.execute("BEGIN")
        for table in clear_order:
            count = conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            conn.execute(f"DELETE FROM {table}")
            if count:
                cleared.append(f"{table} ({count})")
        conn.execute("COMMIT")

        kept = {
            name: conn.execute(f"SELECT COUNT(*) AS n FROM {name}").fetchone()["n"]
            for name in KEEP
            if name in present
        }
    finally:
        conn.close()

    removed = 0
    for name in CLEAR_DIRS:
        directory = config.DATA_DIR / name
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if path.name == ".gitkeep":
                continue
            if path.is_dir():
                import shutil

                shutil.rmtree(path)
            else:
                path.unlink()
            removed += 1

    print("✔ cleared  " + (", ".join(cleared) if cleared else "nothing — already empty"))
    print(f"✔ files    {removed} removed from data/{{{','.join(CLEAR_DIRS)}}}")
    print("✔ kept     " + ", ".join(f"{k} ({v})" for k, v in kept.items()))
    print("✔ kept     data/inbox — the source files are not app state")


if __name__ == "__main__":
    main()
