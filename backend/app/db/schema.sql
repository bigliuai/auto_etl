-- AutoETL app.db — metadata only. Business rows live in per-job DuckDB files.
-- Full DDL, column semantics, and rationale: docs/designs/etl-design_v4.md §3.
--
-- PARTIAL BY DESIGN. This file grows one feature at a time; §3 specifies thirteen
-- tables and only the ones a shipped feature needs are transcribed here. Present:
--
--   users, sessions      auth (register / login / logout)
--   default_settings     the global autonomy dial (§3.3)
--   events               activity feed + audit trail (§3.4)
--   inbox_files          every file pointed at via POST /inbox/add (§3.5)
--   master_schemas       target output formats (§3.6)
--   master_fields        their field lists (§3.7)
--   input_schemas        how to read one vendor feed, and what it becomes (§3.8)
--   input_fields         the source column list (§3.9)
--   mappings             one SQL expression per master field (§3.10)
--
-- Also present, transcribed with the ETL slice: jobs (§3.11), job_events (§3.12),
-- job_overrides (§3.13), ai_interventions (§3.13 — the repair agent's ledger).
--
-- Conventions (§3.0): INTEGER PK rowid aliases · ISO-8601 UTC TEXT timestamps ·
-- 0/1 INTEGER booleans with CHECK · TEXT enums with explicit CHECK · FK cascade
-- rules per §3.0. Statements are IF NOT EXISTS so init_db.py stays idempotent.
--
-- `sessions` and the auth columns on `users` are a deliberate departure from the
-- design: §6 cuts real auth in favour of a fake user chip. We're putting it back.

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;


-- users (§3.2), plus password_hash and last_login_at for real auth.
--
-- email is COLLATE NOCASE so the UNIQUE index folds case: Sajil@Dell.com and
-- sajil@dell.com are one account, which is what every user expects and what
-- company_domain assumes when it splits on '@'.
CREATE TABLE IF NOT EXISTS users (
  id             INTEGER PRIMARY KEY,
  email          TEXT    NOT NULL COLLATE NOCASE UNIQUE,
  display_name   TEXT    NOT NULL CHECK (length(trim(display_name)) > 0),
  company_domain TEXT    NOT NULL,          -- derived from email at insert
  password_hash  TEXT    NOT NULL,          -- 'scrypt$n$r$p$<salt_b64>$<key_b64>'
  last_login_at  TEXT,
  created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);


-- The cookie carries a random 32-byte token; only its sha256 is stored here, so a
-- dump of this table cannot be replayed as a login.
--
-- Rows survive logout (revoked_at set, not deleted) because events.object_type
-- 'session' means the audit trail will reference session ids, and a foreign key
-- into a deleted row is an audit trail with holes in it.
CREATE TABLE IF NOT EXISTS sessions (
  id         INTEGER PRIMARY KEY,
  token_hash TEXT    NOT NULL UNIQUE,       -- sha256 hex of the cookie value
  user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT    NOT NULL,
  expires_at TEXT    NOT NULL,
  revoked_at TEXT                           -- set on logout; NULL while live
);

-- Session lookup is by token_hash (already unique-indexed). This one serves
-- "log out everywhere" and the expiry sweep.
CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions(user_id, expires_at DESC);


-- default_settings (§3.3) — the global autonomy dial, and only that.
--
-- One row, id pinned to 1 by CHECK: this is a single row of policy, not a series, and
-- a table that can only ever hold one row cannot grow a second one for a caller to
-- pick the wrong one of.
--
-- The filesystem roots are deliberately not here. infra/openshell/policy.yaml grants
-- the agent's sandbox its read and write scopes against those same literal paths, so a
-- root that moved at runtime would leave the sandbox pointed at the old one — with
-- nothing failing to say so. They stay deployment config in core/config.py.
--
-- The row is seeded rather than left to appear on first write, because it is the last
-- tier of the resolution in services/autonomy.py: a schema with no override and a
-- global row that does not exist yet is a job with no policy at all. INSERT OR IGNORE
-- keeps init_db idempotent — the pinned id collides with itself on every later run.
CREATE TABLE IF NOT EXISTS default_settings (
  id           INTEGER PRIMARY KEY CHECK (id = 1),   -- singleton row
  autonomy     TEXT    NOT NULL DEFAULT 'review'
                 CHECK (autonomy IN ('manual','review','auto')),
  retry_budget INTEGER NOT NULL DEFAULT 2 CHECK (retry_budget >= 0),
  updated_at   TEXT    NOT NULL,
  updated_by   INTEGER REFERENCES users(id)
);

INSERT OR IGNORE INTO default_settings (id, autonomy, retry_budget, updated_at)
  VALUES (1, 'review', 2, strftime('%Y-%m-%dT%H:%M:%SZ','now'));


-- events (§3.4) — the Inbox activity feed and the audit trail are one table.
--
-- object_id is polymorphic across seven tables, so it is deliberately not a declared
-- FK; the service layer owns that integrity. summary is pre-rendered at insert so the
-- feed renders without parsing JSON or joining five tables.
--
-- The verb and object_type vocabularies are the full §3.14 catalogue, not just the
-- values today's features emit — they are a CHECK, and widening one later means
-- rebuilding the table in SQLite.
CREATE TABLE IF NOT EXISTS events (
  id             INTEGER PRIMARY KEY,
  ts             TEXT    NOT NULL,
  actor          TEXT    NOT NULL CHECK (actor IN ('user','agent','system')),
  actor_user_id  INTEGER REFERENCES users(id),   -- NULL when actor != 'user'
  actor_detail   TEXT,                           -- sub-agent name for agent actors
  verb           TEXT    NOT NULL CHECK (verb IN
                   ('created','edited','committed','deleted','ran','paused',
                    'resumed','fixed','proposed','interrupted','matched',
                    'login','logout')),
  object_type    TEXT    NOT NULL CHECK (object_type IN
                   ('master_schema','input_schema','mapping','field','job',
                    'file','session','settings')),
  object_id      INTEGER,
  summary        TEXT    NOT NULL,
  detail_json    TEXT,
  request_id     TEXT
);

CREATE INDEX IF NOT EXISTS ix_events_ts     ON events(ts DESC);
CREATE INDEX IF NOT EXISTS ix_events_object ON events(object_type, object_id, ts DESC);


-- inbox_files (§3.5) — every file the system has been pointed at.
--
-- Rows are written by POST /inbox/add only. The file is referenced where it lies and
-- never copied, so `path` points at something this system does not own: nothing here
-- ever moves, archives, or deletes it.
--
-- ux_inbox_hash is what makes re-adding idempotent. Point at the same folder next week
-- and only the new files insert; the rest raise IntegrityError and are skipped.
--
-- input_schema_id / match_method / match_confidence were deferred until input_schemas
-- existed — a FK to a missing table fails at insert even for NULL values. They are the
-- output of the three-factor match (§3.8). match_confidence stays NULL for a
-- deterministic match: a regex either matched or it did not, and printing "100%" next
-- to it would overclaim. It is for the triage agent, which is genuinely probabilistic.
CREATE TABLE IF NOT EXISTS inbox_files (
  id                INTEGER PRIMARY KEY,
  path              TEXT    NOT NULL,          -- absolute, where the user pointed
  original_filename TEXT    NOT NULL,
  content_hash      TEXT    NOT NULL,          -- sha256 hex
  size_bytes        INTEGER NOT NULL,
  received_at       TEXT    NOT NULL,
  fingerprint_json  TEXT,                      -- structural sniff result
  sample_path       TEXT,                      -- first ~100 lines, agent-readable copy
  status            TEXT    NOT NULL CHECK (status IN
                      ('received','fingerprinted','matched','drafting',
                       'needs_review','duplicate','rejected')),
  match_method      TEXT    CHECK (match_method IS NULL OR match_method IN
                      ('pattern+structure','agent','human','none')),
  match_confidence  REAL,                      -- 0.0-1.0, agent-set; NULL if deterministic
  input_schema_id   INTEGER REFERENCES input_schemas(id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_inbox_hash   ON inbox_files(content_hash);
CREATE INDEX        IF NOT EXISTS ix_inbox_status ON inbox_files(status, received_at DESC);


-- master_schemas (§3.6) — the company's target output formats, one row per canonical
-- dataset. Every input schema maps *into* one of these, and only committed ones are
-- selectable as a target.
--
-- The partial unique index is the whole point: any number of drafts may be called
-- claims_master while exactly one committed row may. A plain UNIQUE cannot express
-- that, and without it a second commit would silently create an ambiguous target.
CREATE TABLE IF NOT EXISTS master_schemas (
  id           INTEGER PRIMARY KEY,
  name         TEXT    NOT NULL,
  description  TEXT,                            -- context for the draft agent's target pick
  status       TEXT    NOT NULL DEFAULT 'draft'
                 CHECK (status IN ('draft','committed')),
  created_by   INTEGER REFERENCES users(id),
  created_at   TEXT    NOT NULL,
  committed_at TEXT,                            -- NULL while draft
  committed_by INTEGER REFERENCES users(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_master_name_committed
  ON master_schemas(name) WHERE status = 'committed';


-- master_fields (§3.7) — the field list of a target format. Drives three surfaces: the
-- master editor, the *rows* of the Studio mapping grid, and VALIDATE's regex checks.
--
-- UNIQUE(ord) means reordering is a transactional swap, not two UPDATEs — the second
-- one collides with the first inside the same statement otherwise.
CREATE TABLE IF NOT EXISTS master_fields (
  id               INTEGER PRIMARY KEY,
  master_schema_id INTEGER NOT NULL REFERENCES master_schemas(id) ON DELETE CASCADE,
  ord              INTEGER NOT NULL,            -- 1-based output column order
  name             TEXT    NOT NULL,            -- becomes the AS alias, so: legal identifier
  description      TEXT,                        -- highest-signal context the draft agent gets
  dtype            TEXT    NOT NULL DEFAULT 'VARCHAR',   -- a DuckDB type name, used verbatim
  regex            TEXT,                        -- validation pattern; NULL = presence only
  required         INTEGER NOT NULL DEFAULT 0 CHECK (required IN (0,1)),
  example_value    TEXT,
  UNIQUE (master_schema_id, name),
  UNIQUE (master_schema_id, ord)
);


-- input_schemas (§3.8) — one row per (vendor, target master, file structure, version).
-- The row the matcher tests a file against, the Studio edits, and a job points at.
--
-- system_name is NULL while draft: a draft has no stable identity yet, and SQLite's
-- UNIQUE permits multiple NULLs, so this needs no sentinel value.
--
-- filename_patterns_json is a list because one feed outlives one naming convention. A
-- vendor that switches acme_claims_0818.csv to acme_claims_2026-08-21.csv has not
-- become a different feed, and no single regex covers both without also covering names
-- nobody meant. Attaching a file to a schema by hand appends the pattern that would
-- have claimed it, so the next one lands on its own (§3.5's `match_method='human'`).
--
-- The 4-column uniqueness is the versioning rule's enforcement: two concurrent commits
-- of the same lineage fail loudly rather than minting two v3s. It is a partial index
-- rather than a table constraint because a *draft* has no version identity yet — it
-- carries the DEFAULT 1 until commit assigns the real number, exactly as system_name
-- carries NULL. Constraining drafts would mean a vendor could only ever have one
-- unfinished schema per lineage, which is a Schema Studio limitation nobody asked for.
CREATE TABLE IF NOT EXISTS input_schemas (
  id                    INTEGER PRIMARY KEY,
  system_name           TEXT    UNIQUE,         -- '<vendor>_<master>_<ncols|width>_v<n>'
  vendor                TEXT    NOT NULL,
  master_schema_id      INTEGER REFERENCES master_schemas(id) ON DELETE RESTRICT,
  version               INTEGER NOT NULL DEFAULT 1,
  status                TEXT    NOT NULL DEFAULT 'draft'
                          CHECK (status IN ('draft','committed','archived')),
  file_format           TEXT    NOT NULL CHECK (file_format IN ('csv','parquet','fixed')),
  delimiter             TEXT,                   -- csv only, the literal character
  quote_char            TEXT,                   -- csv only
  has_header            INTEGER DEFAULT 1 CHECK (has_header IN (0,1)),
  skip_rows             INTEGER NOT NULL DEFAULT 0,
  encoding              TEXT    NOT NULL DEFAULT 'utf-8',
  row_width             INTEGER,                -- fixed only
  ncols                 INTEGER,                -- csv/parquet
  structure_fingerprint TEXT,                   -- 'hdr:a13f8c2e' | 'fw:318'
  filename_patterns_json TEXT,                  -- {"patterns":[regex,...]}, the matcher's naming factor
  precondition_sql      TEXT,                   -- bare WHERE expression over input fields
  autonomy_override     TEXT,                   -- NULL | 'manual' | 'review' | 'auto:N'
  source_file_id        INTEGER REFERENCES inbox_files(id) ON DELETE SET NULL,
  created_by            INTEGER REFERENCES users(id),
  created_at            TEXT    NOT NULL,
  committed_at          TEXT,
  committed_by          INTEGER REFERENCES users(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_input_lineage_version
  ON input_schemas(vendor, master_schema_id, structure_fingerprint, version)
  WHERE status IN ('committed','archived');

-- The matcher's candidate scan: every committed row, filtered no further in SQL
-- because both remaining factors are regex and hash comparisons.
CREATE INDEX IF NOT EXISTS ix_input_schemas_live ON input_schemas(status, vendor);


-- input_fields (§3.9) — the source file's column list: the vocabulary mapping
-- expressions and preconditions are written against, and for fixed-width files the
-- slicing instructions (cumulative width over ord gives the offsets).
CREATE TABLE IF NOT EXISTS input_fields (
  id                 INTEGER PRIMARY KEY,
  input_schema_id    INTEGER NOT NULL REFERENCES input_schemas(id) ON DELETE CASCADE,
  ord                INTEGER NOT NULL,          -- source column position
  name               TEXT    NOT NULL,          -- header name, or agent-invented col_07
  dtype_guess        TEXT    NOT NULL DEFAULT 'VARCHAR',
  width              INTEGER,                   -- fixed only; SUM(width) = row_width
  sample_values_json TEXT,                      -- JSON array of <=3 strings
  confidence         TEXT CHECK (confidence IS NULL OR confidence IN ('high','med','low')),
  UNIQUE (input_schema_id, name),
  UNIQUE (input_schema_id, ord)
);


-- mappings (§3.10) — one DuckDB scalar expression per master field per input schema.
-- MAP builds its SELECT straight from these rows; the Studio grid is a 1:1 render.
--
-- UNIQUE(input_schema_id, master_field_id) makes the grid's save an upsert and makes
-- two expressions racing for one output column structurally impossible.
--
CREATE TABLE IF NOT EXISTS mappings (
  id              INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id) ON DELETE CASCADE,
  master_field_id INTEGER NOT NULL REFERENCES master_fields(id) ON DELETE RESTRICT,
  expression_sql  TEXT,                         -- NULL = unmapped
  confidence      TEXT CHECK (confidence IS NULL OR confidence IN ('high','med','low')),
  source          TEXT NOT NULL DEFAULT 'agent' CHECK (source IN ('agent','user')),
  syntax_ok       INTEGER CHECK (syntax_ok IS NULL OR syntax_ok IN (0,1)),
  last_edited_by  INTEGER REFERENCES users(id),
  last_edited_at  TEXT,
  -- agent-design_v1 §9: {"fields": ["f_name","l_name"]} — the input columns `identify`
  -- claimed this field from. Purpose is the check, not the record: `set_mapping` can
  -- compare an expression's referenced columns against this and catch a right-shaped
  -- value drawn from the wrong column, deterministically. NULL for a hand-written
  -- mapping — a person editing the grid has no second claim to check themselves against.
  source_fields_json TEXT,
  UNIQUE (input_schema_id, master_field_id)
);

CREATE INDEX IF NOT EXISTS ix_mappings_schema ON mappings(input_schema_id);


-- jobs (§3.11) — one row per execution attempt.
--
-- The policy columns are resolved values, not pointers: `autonomy_mode` and
-- `retry_budget` are copied at creation from job > schema > global, so turning the dial
-- mid-demo cannot retroactively rewrite what a finished job was allowed to do.
--
-- Three row counters rather than two, because "where did my rows go" is the first
-- question anyone asks and PRECONDITION is usually the answer.
--
-- `current_step` is persisted for Resume: an interrupted job re-enters at the step that
-- failed rather than starting over, which matters when IMPORT read 12,003 rows and
-- VALIDATE is the thing that needs another go.
CREATE TABLE IF NOT EXISTS jobs (
  id              INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id) ON DELETE RESTRICT,
  inbox_file_id   INTEGER REFERENCES inbox_files(id) ON DELETE SET NULL,
  parent_job_id   INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  input_path      TEXT    NOT NULL,          -- snapshotted; the inbox row may go away
  output_dir      TEXT    NOT NULL,          -- <runs_root>/<job_id>, created at start
  status          TEXT    NOT NULL CHECK (status IN
                    ('scheduled','queued','running','paused',
                     'interrupted','finished','failed','cancelled')),
  current_step    TEXT    CHECK (current_step IS NULL OR current_step IN
                    ('import','precondition','map','validate','export')),
  current_field   TEXT,                      -- master field name during map/validate
  autonomy_mode   TEXT    NOT NULL CHECK (autonomy_mode IN ('manual','review','auto')),
  retry_budget    INTEGER NOT NULL DEFAULT 1,   -- per issue key; 0 = no AI
  rows_in         INTEGER,                   -- post-import
  rows_kept       INTEGER,                   -- post-precondition
  rows_out        INTEGER,                   -- exported
  error_summary   TEXT,                      -- one sentence for the interrupted card
  scheduled_for   TEXT,
  started_at      TEXT,
  finished_at     TEXT,
  output_purged_at TEXT,                    -- job history remains after generated files go
  created_by      INTEGER REFERENCES users(id),
  created_at      TEXT    NOT NULL
);

-- The Inbox's "recent runs" and the file's own history both read this way.
CREATE INDEX IF NOT EXISTS ix_jobs_recent ON jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS ix_jobs_file   ON jobs(inbox_file_id, created_at DESC);


-- job_events (§3.12) — the append-only log one run renders from.
--
-- `seq` is explicit because two events inside the same second are the norm at DuckDB
-- speed, and ORDER BY ts would render them scrambled. `message` is composed at write
-- time: the timeline prints it verbatim, so the wording lives with the code that knows
-- what happened rather than in a formatter three layers away.
CREATE TABLE IF NOT EXISTS job_events (
  id           INTEGER PRIMARY KEY,
  job_id       INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  seq          INTEGER NOT NULL,             -- 1-based, monotonic within job
  ts           TEXT    NOT NULL,
  kind         TEXT    NOT NULL CHECK (kind IN
                 ('step_start','step_ok','error','ai_proposal','ai_fix',
                  'human_fix','pause','resume','interrupt','export','info')),
  step         TEXT    CHECK (step IS NULL OR step IN
                 ('import','precondition','map','validate','export')),
  field_name   TEXT,
  message      TEXT    NOT NULL,
  payload_json TEXT,
  UNIQUE (job_id, seq)
);

CREATE INDEX IF NOT EXISTS ix_job_events_job ON job_events(job_id, seq);


-- job_overrides (§3.13) — an effective value for this run only.
--
-- The committed input schema is a reusable contract. A repair is evidence that one
-- run needed a different expression, not permission to rewrite that contract. The
-- generic target vocabulary leaves room for metadata/precondition repairs later; this
-- slice writes mapping targets as `mappings.<master_field_id>`.
CREATE TABLE IF NOT EXISTS job_overrides (
  id          INTEGER PRIMARY KEY,
  job_id      INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  target_type TEXT    NOT NULL CHECK (target_type IN ('metadata','mapping','precondition')),
  target_id   TEXT    NOT NULL,
  value       TEXT,
  source      TEXT    NOT NULL CHECK (source IN ('agent','user')),
  created_at  TEXT    NOT NULL,
  UNIQUE (job_id, target_type, target_id)
);

CREATE INDEX IF NOT EXISTS ix_job_overrides_job ON job_overrides(job_id, target_type);


-- ai_interventions (§3.13) — the durable ledger `repair` reasons and the budget
-- manager counts against. One row per attempt, keyed by (job_id, issue_key,
-- attempt_no) so `get_attempts` can hand the agent its own history in order and
-- `budget.consumed` can COUNT(*) WHERE outcome='failed' without a second table.
--
-- evidence_json carries what the agent actually saw — offending values, peek_rows
-- output, the prompt version — so a bad fix is traceable to the exact call that
-- produced it, per §6.1.
CREATE TABLE IF NOT EXISTS ai_interventions (
  id            INTEGER PRIMARY KEY,
  job_id        INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  issue_key     TEXT    NOT NULL,
  attempt_no    INTEGER NOT NULL,
  step          TEXT    CHECK (step IS NULL OR step IN
                  ('import','precondition','map','validate','export')),
  field_name    TEXT,
  error_class   TEXT,
  target_type   TEXT    CHECK (target_type IS NULL OR target_type IN
                  ('metadata','mapping','precondition')),
  target_id     TEXT,
  new_value     TEXT,
  evidence_json TEXT,
  outcome       TEXT    NOT NULL CHECK (outcome IN
                  ('proposed','applied','fixed','failed','reverted','rejected')),
  rationale     TEXT,
  created_at    TEXT    NOT NULL,
  UNIQUE (job_id, issue_key, attempt_no)
);

CREATE INDEX IF NOT EXISTS ix_ai_interventions_issue ON ai_interventions(job_id, issue_key, attempt_no);
