"""End-to-end smoke test: the shortest path that proves the whole chain works.

Drops demo file #1 into data/inbox, waits for the watcher to match it, runs the job,
and asserts output.parquet exists with the expected row count. Exits non-zero if not.

This is the command to run on the GB10 before going on stage — it exercises the
watcher, the two-factor match, DuckDB, the mapping SELECT, validation, and export in
one shot. Passing it means the deterministic half is sound regardless of what the
agent stack is doing.

Run with AUTOETL_AGENT_MODE=bridge to additionally prove the sandbox round-trip, by
dropping demo file #3 (sabotaged) and asserting two ai_interventions rows landed with
outcome='fixed'.
"""
