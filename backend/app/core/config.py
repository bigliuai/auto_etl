"""Process config: filesystem roots and the agent bridge endpoint.

Paths are resolved from the repo root, overridable by env var (AUTOETL_DATA_DIR):

    data/app.db          the SQLite metadata DB (+ -wal / -shm alongside it)
    data/inbox/          watched drop folder
    data/samples/        agent-readable file heads   — sandbox READ scope
    data/proposals/      agent proposal drops        — sandbox WRITE scope
    data/runs/<job_id>/  work.duckdb, output.parquet, sample.csv, run.log

All runtime state under one root: `rm -rf data/*` is a clean demo reset, and the
sandbox policy in infra/openshell/policy.yaml is expressed against these same paths.

Runtime knobs the UI can change (default_autonomy, default_retry_budget, inbox_path,
runs_root, dedupe_enabled) live in the `app_settings` table, not here — §3.3. The
values above are the bootstrap defaults seeded into that table on first run.
"""
