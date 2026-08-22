"""Commit a master schema for each file in scripts/gen_test_variety.py's variety pack,
then ingest the whole folder through intake.add — so data/inbox/variety/ lands in the
app as fingerprinted (and where a committed input schema exists, matched) rows rather
than opaque files on disk.

Idempotent: master schemas are looked up by name before being created, and intake.add
is a no-op on a file it has already hashed.

Run after scripts/gen_test_variety.py:
    .venv/bin/python scripts/seed_variety.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core import config  # noqa: E402
from backend.app.db import connection  # noqa: E402
from backend.app.services import intake, schema_service  # noqa: E402

VARIETY_DIR = config.INBOX_DIR / "variety"

# One master per distinct column shape. `customers` is targeted by two files
# (comma-with-header and comma-without) so the headerless one has somewhere to map
# once someone drafts an input schema for it by hand — headerless files carry no
# structure_fingerprint (fingerprint.py), so they can never auto-match and always need
# that manual step regardless of whether the master exists yet.
MASTERS: list[dict] = [
    {
        "name": "customers",
        "description": "Customer roster — used by both the header and headerless variety samples",
        "fields": [
            {"name": "customer_id", "dtype": "INTEGER", "required": True,
             "example_value": "1001"},
            {"name": "name", "dtype": "VARCHAR", "required": True,
             "example_value": "Ann Smith"},
            {"name": "email", "dtype": "VARCHAR", "required": False,
             "example_value": "ann@example.com"},
            {"name": "signup_date", "dtype": "DATE", "required": False,
             "example_value": "2023-01-15"},
        ],
    },
    {
        "name": "orders",
        "description": "Pipe-delimited order extract",
        "fields": [
            {"name": "order_id", "dtype": "INTEGER", "required": True, "example_value": "5001"},
            {"name": "customer_id", "dtype": "INTEGER", "required": True, "example_value": "1001"},
            {"name": "order_date", "dtype": "DATE", "required": False, "example_value": "2023-07-01"},
            {"name": "total_amount", "dtype": "DECIMAL(12,2)", "required": True, "example_value": "249.99"},
        ],
    },
    {
        "name": "inventory",
        "description": "Tab-delimited warehouse stock levels",
        "fields": [
            {"name": "sku", "dtype": "VARCHAR", "required": True, "example_value": "SKU-100"},
            {"name": "warehouse", "dtype": "VARCHAR", "required": True, "example_value": "EAST"},
            {"name": "qty_on_hand", "dtype": "INTEGER", "required": True, "example_value": "340"},
            {"name": "reorder_point", "dtype": "INTEGER", "required": False, "example_value": "50"},
        ],
    },
    {
        "name": "transactions",
        "description": "Semicolon-delimited EU-style transaction extract",
        "fields": [
            {"name": "txn_id", "dtype": "VARCHAR", "required": True, "example_value": "T-9001"},
            {"name": "account_iban", "dtype": "VARCHAR", "required": True,
             "example_value": "DE44500105175407324931"},
            {"name": "amount_eur", "dtype": "VARCHAR", "required": True,
             "description": "Comma decimal separator in source — cast after replacing ',' with '.'",
             "example_value": "1250,00"},
            {"name": "currency", "dtype": "VARCHAR", "required": False, "example_value": "EUR"},
        ],
    },
    {
        "name": "employees",
        "description": "Fixed-width HR extract",
        "fields": [
            {"name": "employee_id", "dtype": "VARCHAR", "required": True, "example_value": "E10023"},
            {"name": "name", "dtype": "VARCHAR", "required": True, "example_value": "Grace Hopper"},
            {"name": "department", "dtype": "VARCHAR", "required": False, "example_value": "ENGINEERING"},
            {"name": "salary", "dtype": "DECIMAL(12,2)", "required": False, "example_value": "134500"},
        ],
    },
    {
        "name": "product_ids",
        "description": "Single-column product identifier list",
        "fields": [
            {"name": "product_id", "dtype": "VARCHAR", "required": True, "example_value": "P-0001"},
        ],
    },
    {
        "name": "clients",
        "description": "Latin-1 encoded client list (accented names)",
        "fields": [
            {"name": "id", "dtype": "INTEGER", "required": True, "example_value": "1"},
            {"name": "nom", "dtype": "VARCHAR", "required": True, "example_value": "François Müller"},
            {"name": "ville", "dtype": "VARCHAR", "required": False, "example_value": "Zürich"},
        ],
    },
    {
        "name": "shipments",
        "description": "Shipment tracking extract (parquet)",
        "fields": [
            {"name": "shipment_id", "dtype": "VARCHAR", "required": True, "example_value": "SH-1"},
            {"name": "sku", "dtype": "VARCHAR", "required": True, "example_value": "SKU-100"},
            {"name": "qty", "dtype": "INTEGER", "required": True, "example_value": "50"},
            {"name": "ship_date", "dtype": "DATE", "required": False, "example_value": "2023-07-05"},
            {"name": "status", "dtype": "VARCHAR", "required": False, "example_value": "DELIVERED"},
        ],
    },
]


def _demo_user() -> dict | None:
    """Attribute events to the demo user if seed_demo.py has already created one;
    fall back to the system actor rather than failing when it hasn't."""
    with connection.read() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", ("demo@dell.com",)
        ).fetchone()
    return dict(row) if row else None


def _ensure_master(spec: dict, user: dict | None) -> dict:
    for row in schema_service.list_masters():
        if row["name"] == spec["name"]:
            if row["status"] != "committed":
                return schema_service.commit_master(row["id"], user=user)
            return row
    master = schema_service.create_master(spec["name"], spec["description"], spec["fields"], user=user)
    return schema_service.commit_master(master["id"], user=user)


def main() -> None:
    config.ensure_dirs()
    connection.init_db()
    user = _demo_user()

    print("committing master schemas:")
    for spec in MASTERS:
        master = _ensure_master(spec, user)
        print(f"  {master['name']:14s} ({len(master['fields'])} fields) — {master['status']}")

    if not VARIETY_DIR.is_dir():
        print(f"\n! {VARIETY_DIR} does not exist — run scripts/gen_test_variety.py first")
        return

    print(f"\ningesting {VARIETY_DIR}:")
    result = intake.add(str(VARIETY_DIR), recursive=True, user=user)
    for row in result["added"]:
        print(f"  added     {row['original_filename']}")
    for row in result["duplicates"]:
        print(f"  duplicate {Path(row['path']).name} (already inbox file {row['existing_file_id']})")
    for row in result["rejected"]:
        print(f"  rejected  {Path(row['path']).name} — {row['reason']}")

    print(
        f"\n{len(result['added'])} added, {len(result['duplicates'])} duplicate, "
        f"{len(result['rejected'])} rejected out of {result['scanned']} scanned"
    )
    print(
        "\nMaster schemas are committed and ready as targets; no input schema has been "
        "drafted or committed yet for any of these files, so they'll show up in the "
        "Inbox as fingerprinted/unmatched. Draft + map + commit an input schema per "
        "file (Studio, or POST /schemas/input/from-file) to make one matchable."
    )


if __name__ == "__main__":
    main()
