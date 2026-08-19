-- AutoETL app.db — metadata only. Business rows live in per-job DuckDB files.
-- Full DDL, column semantics, and rationale: docs/designs/etl-design_v4.md §3.
--
-- PARTIAL BY DESIGN. This file grows one feature at a time; §3 specifies thirteen
-- tables and only the ones a shipped feature needs are transcribed here. Present:
--
--   users, sessions      auth (register / login / logout)
--   events               activity feed + audit trail (§3.4)
--   inbox_files          every file pointed at via POST /inbox/add (§3.5)
--
-- Still in §3, not yet needed: default_settings, master_schemas, master_fields,
-- input_schemas, input_fields, mappings, jobs, job_events, ai_interventions,
-- job_overrides.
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
-- Deferred to the schema slice, because a FK to a table that does not exist yet fails
-- even for NULL values: input_schema_id, match_method, match_confidence (§3.5). There
-- is no matching to record until input_schemas is transcribed.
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
                       'needs_review','duplicate','rejected'))
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_inbox_hash   ON inbox_files(content_hash);
CREATE INDEX        IF NOT EXISTS ix_inbox_status ON inbox_files(status, received_at DESC);
