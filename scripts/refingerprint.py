#!/usr/bin/env python3
"""Recompute every stored structure fingerprint after the §3.5 hashing rule changed.

The header hash now covers *how* a file is read — its delimiter, or its format when it
has none — not just what its columns are called. Rows fingerprinted under the old rule
still hold the old hash, and a stale hash is worse than none: an inbox file would stop
matching the schema drafted from it, because the file re-sniffs to a new value while
the schema keeps the old one.

Both sides are rewritten from the same source of truth — the file on disk — so they
cannot end up disagreeing:

    inbox_files.fingerprint_json      re-sniffed from `path`
    input_schemas.structure_fingerprint   re-derived from that file's new fingerprint

A schema whose source file is gone cannot be recomputed and is reported, not guessed
at: its lineage is whatever it was, and inventing a hash would silently re-point it.

    .venv/bin/python scripts/refingerprint.py --dry-run   # show, change nothing
    .venv/bin/python scripts/refingerprint.py             # apply
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.db import connection            # noqa: E402
from app.services import fingerprint     # noqa: E402


def _refingerprint(conn, apply: bool) -> tuple[int, int, list[str]]:
    notes: list[str] = []
    fresh: dict[int, dict] = {}
    files_changed = 0

    for row in conn.execute("SELECT id, path, original_filename, fingerprint_json FROM inbox_files"):
        path = Path(row["path"])
        if not path.exists():
            notes.append(f"file {row['id']} ({row['original_filename']}): path is gone, left as is")
            continue
        try:
            fp = fingerprint.sniff(path)
        except fingerprint.UnreadableFile as exc:
            notes.append(f"file {row['id']} ({row['original_filename']}): unreadable ({exc}), left as is")
            continue

        fresh[row["id"]] = fp
        before = json.loads(row["fingerprint_json"]) if row["fingerprint_json"] else {}
        if before.get("header_hash") == fp.get("header_hash"):
            continue
        files_changed += 1
        print(f"  file {row['id']:>3}  {row['original_filename']:<24} "
              f"{fingerprint.structure_fingerprint(before) or '—':<14} → "
              f"{fingerprint.structure_fingerprint(fp) or '—'}")
        if apply:
            conn.execute(
                "UPDATE inbox_files SET fingerprint_json = ? WHERE id = ?",
                (json.dumps(fp), row["id"]),
            )

    schemas_changed = 0
    for row in conn.execute(
        "SELECT id, system_name, vendor, source_file_id, structure_fingerprint "
        "FROM input_schemas ORDER BY id"
    ):
        name = row["system_name"] or f"{row['vendor']} (draft {row['id']})"
        fp = fresh.get(row["source_file_id"])
        if fp is None:
            notes.append(f"schema {row['id']} ({name}): no readable source file, fingerprint left as is")
            continue
        after = fingerprint.structure_fingerprint(fp)
        if after == row["structure_fingerprint"]:
            continue
        schemas_changed += 1
        print(f"  schema {row['id']:>3}  {name:<24} {row['structure_fingerprint'] or '—':<14} → {after or '—'}")
        if apply:
            conn.execute(
                "UPDATE input_schemas SET structure_fingerprint = ? WHERE id = ?",
                (after, row["id"]),
            )

    return files_changed, schemas_changed, notes


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true", help="print the changes, write nothing")
    args = ap.parse_args()

    apply = not args.dry_run
    print("Re-fingerprinting" if apply else "Re-fingerprinting (dry run)")
    # A dry run needs no rollback: `apply` gates every UPDATE, so the transaction
    # commits an empty changeset. Calling rollback here would fight the context
    # manager for control of the same transaction.
    with connection.transaction() as conn:
        files_changed, schemas_changed, notes = _refingerprint(conn, apply)

    print(f"\n{files_changed} file(s), {schemas_changed} schema(s) "
          f"{'updated' if apply else 'would change'}")
    for note in notes:
        print(f"  note: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
