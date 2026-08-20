"""Seed the demo: one user, the master schemas, one committed input schema for the
known vendor, and the default_settings row. Copies fixtures/demo into data/inbox on demand.

Idempotent — `make reset` wipes data/ and runs this, and running it twice over a live
database changes nothing. Everything it creates is looked up first.

`default_settings` is not written yet: §3.3's table lands with the autonomy dial, and a
seed that inserts into a table the schema does not declare would fail every reset.

The committed acme schema is the point of the whole script. Without it a fresh database
has nothing for the matcher to match against, so every file the demo adds lands
unmatched and the Inbox looks broken rather than empty.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core import config  # noqa: E402
from backend.app.db import connection  # noqa: E402
from backend.app.services import auth_service, intake, schema_service  # noqa: E402

DEMO_EMAIL = "demo@dell.com"
DEMO_PASSWORD = "hunter2"
DEMO_NAME = "Demo"

# The known-clean vendor file (§6's demo file 1). Written here rather than committed to
# the repo because data/inbox is gitignored — `make reset` deletes it, and a demo that
# only works before the first reset is not a demo.
KNOWN_CLEAN_NAME = "acme_claims_0817.csv"
KNOWN_CLEAN = (
    "claim_id,member_id,dob,paid_amt\n"
    "C001,M100,1990-01-01,120.50\n"
    "C002,M101,1985-03-14,80.00\n"
)

CLAIMS_MASTER_FIELDS = [
    {"name": "member_id", "dtype": "VARCHAR", "regex": r"^[A-Z]\d{3}$", "required": True,
     "description": "Vendor's member identifier", "example_value": "M100"},
    {"name": "full_name", "dtype": "VARCHAR", "required": False,
     "description": "Patient name, title case", "example_value": "Ann Smith"},
    {"name": "dob", "dtype": "DATE", "regex": r"^\d{4}-\d{2}-\d{2}$", "required": True,
     "description": "Patient date of birth, ISO-8601", "example_value": "1985-03-14"},
    {"name": "claim_amount", "dtype": "DECIMAL(12,2)", "required": True,
     "description": "Amount paid on the claim", "example_value": "120.50"},
    {"name": "plan_code", "dtype": "VARCHAR", "required": False,
     "description": "Benefit plan code", "example_value": "GOLD"},
]

# Deliberately not every field: `full_name` has no source column in the acme feed, and
# leaving it empty is what makes the Studio's 🟡 state visible on a real schema.
ACME_MAPPINGS = {
    "member_id": "member_id",
    "dob": "TRY_CAST(dob AS DATE)",
    "claim_amount": "TRY_CAST(paid_amt AS DECIMAL(12,2))",
}


def _demo_user() -> dict:
    """Read straight from `users` rather than through auth_service: the service has no
    lookup-by-email of its own, and inventing one for a seed script would put a
    user-enumeration helper in the API layer for no other caller."""
    conn = connection.connect()
    try:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (DEMO_EMAIL,)).fetchone()
    finally:
        conn.close()
    if row is not None:
        return dict(row)
    return auth_service.register(DEMO_EMAIL, DEMO_PASSWORD, DEMO_NAME)


def _claims_master(user: dict) -> dict:
    for row in schema_service.list_masters():
        if row["name"] == "claims_master" and row["status"] == "committed":
            return row
    master = schema_service.create_master(
        "claims_master",
        "Canonical claims feed consumed by the warehouse",
        CLAIMS_MASTER_FIELDS,
        user=user,
    )
    return schema_service.commit_master(master["id"], user=user)


def _known_clean_file() -> Path:
    """The demo's first file, on disk under INGEST_ROOTS."""
    folder = config.INBOX_DIR / "acme"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / KNOWN_CLEAN_NAME
    if not path.exists():
        path.write_text(KNOWN_CLEAN, encoding="utf-8")
    return path


def _acme_schema(user: dict, master: dict) -> dict | None:
    """Draft an input schema from the known-clean file, map the required fields, commit.

    After this the matcher has something to match: the next acme_claims_*.csv with the
    same four columns lands as `matched` without anybody touching the UI.
    """
    for row in schema_service.list_inputs(status="committed", vendor="acme"):
        return row

    result = intake.add(str(_known_clean_file()), user=user)
    if result["added"]:
        file_row = result["added"][0]
    elif result["duplicates"]:
        conn = connection.connect()
        try:
            file_row = dict(
                conn.execute(
                    "SELECT * FROM inbox_files WHERE id = ?",
                    (result["duplicates"][0]["existing_file_id"],),
                ).fetchone()
            )
        finally:
            conn.close()
    else:
        print("  ! the known-clean file was rejected; skipping the input schema")
        return None

    schema = schema_service.create_input_from_file(
        file_row["id"], "acme", master["id"], user=user
    )
    for mapping in schema["mappings"]:
        expression = ACME_MAPPINGS.get(mapping["master_field_name"])
        if expression:
            schema_service.set_mapping(
                schema["id"], mapping["master_field_id"],
                {"expression_sql": expression, "confidence": "high"}, user=user,
            )
    return schema_service.commit_input(schema["id"], user=user)


def _copy_fixtures() -> int:
    """fixtures/demo holds whatever demo files the repo carries; data/inbox is wiped by
    `make reset`, so they are copied back in rather than referenced in place."""
    import shutil

    source = config.REPO_ROOT / "fixtures" / "demo"
    if not source.is_dir():
        return 0
    target = config.INBOX_DIR / "demo"
    target.mkdir(parents=True, exist_ok=True)
    copied = 0
    for path in sorted(source.iterdir()):
        if path.is_file() and path.suffix.lower() != ".md":
            shutil.copy2(path, target / path.name)
            copied += 1
    return copied


def main() -> None:
    config.ensure_dirs()
    connection.init_db()

    user = _demo_user()
    master = _claims_master(user)
    schema = _acme_schema(user, master)
    copied = _copy_fixtures()

    print(f"✔ user          {user['email']} / {DEMO_PASSWORD}")
    print(f"✔ master schema {master['name']} ({len(master['fields'])} fields, committed)")
    if schema:
        print(f"✔ input schema  {schema['system_name']} — matches {schema['filename_pattern']}")
    if copied:
        print(f"✔ fixtures      {copied} file(s) copied into {config.INBOX_DIR / 'demo'}")


if __name__ == "__main__":
    main()
