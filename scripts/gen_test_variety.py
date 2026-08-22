"""Generate a variety pack of test files under data/inbox/variety/ for exercising
intake's fingerprint/sniff logic (backend/app/services/fingerprint.py) by hand.

Covers: comma/pipe/tab/semicolon delimiters, with and without a header row, a
fixed-width layout, a single-column file, a latin-1-encoded file, and a parquet
file — each with a different column set so nothing accidentally cross-matches.

Not part of the seed/demo path (scripts/seed_demo.py) — run directly:
    .venv/bin/python scripts/gen_test_variety.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core import config  # noqa: E402

OUT = config.INBOX_DIR / "variety"


def write(name: str, content: str, encoding: str = "utf-8") -> None:
    path = OUT / name
    path.write_text(content, encoding=encoding)
    print(f"  {name}")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"writing into {OUT}")

    # 1. comma-delimited, with header
    write(
        "customers_comma_header.csv",
        "customer_id,name,email,signup_date\n"
        "1001,Ann Smith,ann@example.com,2023-01-15\n"
        "1002,Ben Jones,ben@example.com,2023-02-20\n"
        "1003,Cara Lee,cara@example.com,2023-03-05\n",
    )

    # 2. comma-delimited, no header (same shape as above, but headerless)
    write(
        "customers_comma_noheader.csv",
        "1004,Dev Patel,dev@example.com,2023-04-11\n"
        "1005,Eva Brown,eva@example.com,2023-05-22\n"
        "1006,Finn Wolfe,finn@example.com,2023-06-30\n",
    )

    # 3. pipe-delimited, with header
    write(
        "orders_pipe_header.psv",
        "order_id|customer_id|order_date|total_amount\n"
        "5001|1001|2023-07-01|249.99\n"
        "5002|1002|2023-07-03|89.50\n"
        "5003|1003|2023-07-04|12.00\n",
    )

    # 4. tab-delimited, with header
    write(
        "inventory_tab_header.tsv",
        "sku\twarehouse\tqty_on_hand\treorder_point\n"
        "SKU-100\tEAST\t340\t50\n"
        "SKU-101\tEAST\t12\t25\n"
        "SKU-102\tWEST\t980\t100\n",
    )

    # 5. semicolon-delimited, with header (common EU export convention)
    write(
        "transactions_semicolon_header.csv",
        "txn_id;account_iban;amount_eur;currency\n"
        "T-9001;DE44500105175407324931;1250,00;EUR\n"
        "T-9002;FR7630006000011234567890189;89,90;EUR\n"
        "T-9003;NL91ABNA0417164300;15,00;EUR\n",
    )

    # 6. fixed-width text (equal-length lines, no delimiter)
    rows = [
        ("E10023", "Grace Hopper", "ENGINEERING", "0134500"),
        ("E10047", "Alan Turing  ", "RESEARCH   ", "0128900"),
        ("E10091", "Ada Lovelace ", "ENGINEERING", "0141200"),
    ]
    fw_lines = [f"{eid:<8}{name:<14}{dept:<12}{sal:>8}" for eid, name, dept, sal in rows]
    write("employees_fixed_width.txt", "\n".join(fw_lines) + "\n")

    # 7. single-column file, no delimiter, with a header
    write(
        "product_ids_single_column.txt",
        "product_id\nP-0001\nP-0002\nP-0003\nP-0004\n",
    )

    # 8. latin-1 encoded csv (accented names — exercises the decode fallback)
    write(
        "clients_latin1.csv",
        "id,nom,ville\n1,François Müller,Zürich\n2,Élodie Bernard,Montréal\n",
        encoding="latin-1",
    )

    # 9. parquet, its own column set
    import duckdb

    parquet_path = OUT / "shipments.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            """
            COPY (
                SELECT * FROM (VALUES
                    ('SH-1', 'SKU-100', 50, '2023-07-05', 'DELIVERED'),
                    ('SH-2', 'SKU-101', 10, '2023-07-06', 'IN_TRANSIT'),
                    ('SH-3', 'SKU-102', 200, '2023-07-07', 'PENDING')
                ) AS t(shipment_id, sku, qty, ship_date, status)
            ) TO '{}' (FORMAT PARQUET)
            """.format(str(parquet_path).replace("'", "''"))
        )
    finally:
        con.close()
    print(f"  {parquet_path.name}")

    print(f"\ndone — {len(list(OUT.iterdir()))} files in {OUT}")
    print(f'add them with: POST /inbox/add {{"path": "{OUT}", "recursive": true}}')


if __name__ == "__main__":
    main()
