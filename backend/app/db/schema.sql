-- AutoETL app.db — metadata only. Business rows live in per-job DuckDB files.
-- Full DDL, column semantics, and rationale: docs/designs/etl-design_v4.md §3.
--
-- PARTIAL BY DESIGN. This file grows one feature at a time; §3 specifies thirteen
-- tables and only the ones a shipped feature needs are transcribed here. Present:
--
--   users, sessions      auth (register / login / logout)
--
-- Still in §3, not yet needed: default_settings, events, inbox_files,
-- master_schemas, master_fields, input_schemas, input_fields, mappings,
-- jobs, job_events, ai_interventions, job_overrides.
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
