-- AutoETL app.db — metadata only. Business rows live in per-job DuckDB files.
-- Full DDL, column semantics, and rationale: docs/designs/etl-design_v4.md §3.
--
-- Thirteen tables in five groups:
--   Identity & audit   users, app_settings, events
--   Intake             inbox_files
--   Schema definitions master_schemas, master_fields, input_schemas, input_fields, mappings
--   Execution          jobs, job_events
--   Self-healing       ai_interventions, job_overrides
--
-- Conventions (§3.0): INTEGER PK rowid aliases · ISO-8601 UTC TEXT timestamps ·
-- 0/1 INTEGER booleans with CHECK · `_json` TEXT columns validated by Pydantic ·
-- TEXT enums with explicit CHECK (catalogue in §3.14) · FK cascade rules per §3.0.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- TODO: transcribe the CREATE TABLE / CREATE INDEX statements from §3.2–§3.15.
