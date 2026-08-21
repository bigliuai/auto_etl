# AutoETL — Detailed Design
**Dell x NVIDIA GB10 Hackathon · One-day build · Local always-on business agent**

Point the agent at a file or a folder. Files become clean, validated, schema-mapped data with minimal human input. The human is a reviewer, not an operator: the agent drafts schemas, runs jobs, and self-corrects; the UI exists to approve, edit, and audit what the agent did.

---

## 1. System Architecture (everything on the GB10)

```
┌─────────────────────────── Dell Pro Max / GB10 ───────────────────────────┐
│                                                                           │
│  React SPA (localhost:3000)                                               │
│      │  REST + WebSocket (job/feed events)                                │
│      ▼                                                                    │
│  Backend API — FastAPI (localhost:8000)         « the deterministic half »│
│   ├── Auth & audit middleware                                             │
│   ├── Schema service        (CRUD, versioning, commit)                    │
│   ├── Job service           (state machine, scheduler, retry budgets)     │
│   ├── Intake service        (add a file or folder by path, no copies)     │
│   ├── ETL engine            (DuckDB: import → precondition → map →        │
│   │                          validate → export)                          │
│   └── Agent bridge ─────────────────┐                                     │
│                                     ▼                                     │
│  NVIDIA NemoClaw  (deploys & manages the agentic half, one command)       │
│   └── OpenClaw agent runtime        « the agentic half »                  │
│        sub-agents: triage · schema-draft · fix-it                         │
│        running inside NVIDIA OpenShell sandboxes                          │
│         • zero-permission start, policy-scoped file access                │
│         • no network egress (local-first by policy)                       │
│         • inference routed to on-device Nemotron (installed by NemoClaw)  │
│                                                                           │
│  SQLite (app.db: schemas, jobs, events, users)                            │
│  Filesystem: /data/inbox  /data/runs/<id>/  /data/samples/  /data/proposals/ │
└───────────────────────────────────────────────────────────────────────────┘
```

The system is deliberately split into two halves. Everything with hard correctness requirements — the job state machine, versioning, retry-budget accounting, the ETL execution itself — lives in plain deterministic FastAPI/DuckDB code. Everything that requires judgment — reading a strange file and drafting a schema, diagnosing a failed validation and rewriting a mapping — is delegated across the agent bridge to OpenClaw sub-agents. The agents never mutate application state directly: they write *proposals*, and the backend applies them under the autonomy policy. That boundary is what makes the demo trustworthy and the audit trail complete.

**Why DuckDB for the ETL engine:** the mapping logic your users write *is SQL*. DuckDB executes `CONCAT(INITCAP(f_name), ' ', INITCAP(l_name))` natively, reads CSV/parquet/fixed-width directly, gives you `EXPLAIN`-level syntax checking for free, and runs in-process with zero setup. Your "syntax error highlighting" feature becomes: send the expression to DuckDB with `PREPARE`, surface the error message.

**Stack requirement.** The three stacks are not interchangeable options — they nest: NemoClaw is the deployment layer that runs OpenClaw and installs both OpenShell and a local Nemotron model. Adopting NemoClaw therefore satisfies the 2-of-3 requirement by using all three, each with a distinct, defensible role. Section 5 details exactly how.

---

## 2. Frontend — Detailed Design

Single-page React app. Three routes plus a modal layer.

```
/            → Inbox            (feed + file picker + stats)
/schema/:id  → Schema Studio    (review/edit a draft or committed schema)
/job/:id     → Job Timeline     (live job detail, all states)
⌘K           → Agent bar        (optional, cut first if short on time)
```

Global state: one WebSocket connection streams `feed_event` messages; a lightweight store (Zustand) holds `feedCards[]`, `activeJob`, `activeSchema`. Everything else is fetched per-route.

### 2.1 Inbox (`/`)

Layout, top to bottom:

**Header strip** — product name, autonomy dial for the *default* policy (Manual / Review-first / Autopilot·N), two stat chips ("Schemas: 6 committed · 2 drafts", "Jobs today: 4 ✅ 1 ⛔"), and the user chip (fake login is fine).

**File picker** — a browser over the GB10's own filesystem, opening at `data/inbox/` and bounded by `INGEST_ROOTS`. It lists directories from `GET /fs/list`; picking a file or a folder POSTs that path to `/inbox/add`. Nothing is uploaded and nothing is copied — the picker exists precisely because a browser will not hand JavaScript a real filesystem path, so the server has to be the side that knows what is on disk. The panel animates into a "fingerprinting…" card immediately so the agent feels alive.

**Activity feed** — a reverse-chronological list of cards, filterable by a search bar (matches vendor, schema name, status, filename). Card types:

| Card | Trigger | Body | Actions |
|---|---|---|---|
| `job_running` | file matched a committed schema | schema name, row count, progress bar, live step ("mapping 12/38 fields") | Open timeline · Pause |
| `job_done` | job finished | rows in/out, duration, output path, "🤖 2 self-corrections" badge if any | Open timeline · Open output |
| `schema_draft` | unknown file, agent drafted an input schema | vendor guess, detected format ("pipe-delimited, 42 cols"), matched master schema guess, confidence | **Review draft** · Discard |
| `job_interrupted` | agent exhausted retry budget | the blocking issue in one sentence + last failed fix | **Fix & resume** · Restart |
| `job_scheduled` | user scheduled | next run time | Run now · Edit schedule |
| `audit` | any user/agent action (collapsed group) | "sajil edited mapping `dob` on acme_…_v3" | expand |

The audit trail requirement and the feed are the same table (`events`) — one build, two spec boxes checked.

### 2.2 Schema Studio (`/schema/:id`)

Two-panel layout with a sticky footer.

**Left panel — Sample viewer (40% width).** Renders the first 50 rows of the sample/triggering file. For delimited files, a table with detected columns; for fixed-width, a monospace view with draggable column-boundary guides (stretch goal — static colored spans are fine for day one). Clicking a mapping row on the right highlights its source columns here. This grounding is what makes review fast.

**Right panel — the draft (60%), four collapsible sections matching your original subsections:**

1. **File metadata.** Format, delimiter/widths, skip rows, encoding, target master schema (searchable select over committed masters), filename pattern (agent-suggested regex with a live tester: paste a filename, see match/no-match). Each agent-filled value carries a confidence badge: 🟢 high · 🟡 check me · 🔴 guess. Yellow/red fields are auto-expanded; green ones collapsed. The human reviews only what's flagged.
2. **Field listing.** Editable table: name, type guess, width (fixed-width only), sample values (pulled from left panel). Add/remove/reorder rows.
3. **Precondition.** One SQL WHERE-expression input with live DuckDB syntax check (debounced 500 ms) and a "rows passing: 11,204 / 12,003" live count against the sample.
4. **Field mapping** — the centerpiece. One row per master field:

```
[master field]   [required●]  [SQL expression input.....................]  [✓/✗]  [↻] [💬]
full_name             ●       CONCAT(INITCAP(f_name),' ',INITCAP(l_name))    ✓      ↻   💬
dob                   ●       TO_DATE(dob_raw,'MMDDYYYY')                    ✗ err  ↻   💬
```

`✓/✗` = live syntax + a preview chip showing the expression evaluated on row 1 of the sample. `↻` = regenerate this one mapping. `💬` = one-line instruction box ("it's last-name-first, fix it") that calls the agent with that field's context only. Unmapped **required** fields pin to the top with a warning banner; commit is blocked until they're mapped or explicitly waived. A slim right rail lists available functions (CONCAT, SPLIT_PART, REPLACE, INITCAP, TRY_CAST, TO_DATE…) — clicking inserts at cursor.

**Master-schema mode** (same route, `type=master`): left panel accepts a pasted spec or sample *output* file; right panel is a single section — field name, description, regex, required toggle — agent-drafted, human-reviewed, same confidence badges.

**Sticky footer:** `Save draft` (persists partial state → shows as in-progress card in Inbox) · `Run test on sample` (dry-run ETL on the sample file, opens a mini timeline inline) · `Commit vN` (assigns the system-generated name `<vendor>_<master>_<ncols|width>_v<n>`, bumping the version if the tuple already exists).

### 2.3 Job Timeline (`/job/:id`)

**Header:** job name, status pill, input/output paths, schema link, started/elapsed, and the per-job autonomy override (retry-budget stepper). Header actions vary by state — Finished: `Rerun` (always to a fresh `/data/runs/<new_id>/`, never overwriting) · Paused: `Resume / Restart / Schedule` · Scheduled: `Run now / Edit` · Interrupted: `Resume` (enabled once the blocker is resolved).

**Body: vertical event timeline**, streamed live over the WebSocket:

```
09:41:02  ▶ Import started — acme_claims_0817.txt (12,003 rows expected)
09:41:04  ⚠ Import failed — delimiter mismatch (metadata: "|", detected: TAB)
09:41:05  🤖 Fix attempt 1/2 · patched file metadata            [view diff]
09:41:07  ✔ Import OK on retry — 12,003 rows
09:41:09  ▶ Precondition — 11,204 rows retained
09:41:12  ⚠ Validation failed — dob: 214/11,204 rows fail ^\d{4}-\d{2}-\d{2}$
09:41:14  🤖 Fix attempt 1/2 · rewrote mapping                   [view diff]
09:41:16  ✔ Validation passed
09:41:18  ✔ Export complete → /data/runs/93/output.parquet       [sample ▾]
```

**Every 🤖 event expands into a diff card:** left = old value, right = agent's new value, below = the evidence the agent saw (error log excerpt + 3 offending sample values + the raw source values behind them). Buttons: `Keep` · `Revert & edit`. Reverting on a finished job offers `Rerun with my version`.

**Interrupted state:** timeline stops at the blocker; a red panel shows the issue, the agent's exhausted attempts (each a diff card), and an inline editor pre-loaded with the failing mapping/metadata plus the same evidence bundle the agent had. Human edits → syntax check → `Resume` continues from the failed step, not from scratch.

A collapsed `Job config` drawer holds the rest: schedule, retry budget, output dir — editable where the state allows (your spec's "change what can be changed").

### 2.4 Autonomy model (the customization story)

One dial, three positions, settable globally and overridable per input schema and per job:

| Mode | Agent may draft | Agent may run | Agent may self-fix |
|---|---|---|---|
| Manual | on request only | never (human clicks Run) | never |
| Review-first | yes, human approves before commit | after approval | proposes fixes, human applies |
| Autopilot·N | yes, auto-commits high-confidence drafts as v1 *drafts* pending review | yes, on file drop | yes, ≤ N attempts per issue |

Retry-budget semantics (exactly your spec): the counter is scoped to an *issue key* — `(step, field?, error_class)`. A new issue key gets a fresh budget; only consecutive failed fixes on the same key decrement it. Budget exhausted → `INTERRUPTED`.

---

## 3. Data Model (SQLite)

`app.db` holds **metadata only** — who defined what, what ran, what the agent changed. Business rows never land here: input rows live transiently in a per-job DuckDB database under `/data/runs/<job_id>/work.duckdb`, and outputs are parquet + a 100-row CSV sample in the same directory. SQLite stores *paths and counts*, never payload columns. That keeps the DB a few hundred KB even after a day of demos and makes the whole app state copyable with `cp app.db`.

Thirteen tables in five groups:

| Group | Tables | Answers |
|---|---|---|
| Identity & audit | `users`, `default_settings`, `events` | who acted, what the global policy is, what happened |
| Intake | `inbox_files` | what arrived, how it was identified |
| Schema definitions | `master_schemas`, `master_fields`, `input_schemas`, `input_fields`, `mappings` | the target format, the source format, the SQL between them |
| Execution | `jobs`, `job_events` | what ran, and the timeline it renders |
| Self-healing | `ai_interventions`, `job_overrides` | what the agent proposed/changed, and the run-scoped value in force |

### 3.0 Conventions

- **Primary keys.** Every table uses `id INTEGER PRIMARY KEY` — a rowid alias, so SQLite auto-assigns and it's the cheapest possible join key. `default_settings` uses one too, pinned to `1` with a `CHECK` — it holds a single row of global policy, not a series.
- **Timestamps.** `TEXT` in ISO-8601 UTC with a `Z` suffix (`'2026-08-17T09:41:02Z'`). Sorts lexicographically = sorts chronologically, and it round-trips through JSON to the React app without a serializer. SQLite has no native date type; don't fight it.
- **Booleans.** `INTEGER` holding `0` or `1`, with a `CHECK (col IN (0,1))`.
- **JSON columns.** `TEXT` suffixed `_json`, always a JSON object (never a bare array or scalar), validated by a Pydantic model at the API boundary before insert. Queryable with SQLite's `json_extract()` when needed.
- **Enums.** `TEXT` with an explicit `CHECK (col IN (...))`. Cheap self-documentation, and it turns a typo in agent-proposed JSON into an immediate insert failure instead of a card that renders blank. Full catalogue in §3.14.
- **Foreign keys.** `PRAGMA foreign_keys = ON` at every connection open (SQLite defaults it *off* — easy to forget, and silently gives you no referential integrity). Child rows that only exist as part of a parent definition (`master_fields`, `input_fields`, `mappings`, `job_events`, `ai_interventions`, `job_overrides`) are `ON DELETE CASCADE`. Structural references between independent entities (`jobs.input_schema_id`, `mappings.master_field_id`) are `ON DELETE RESTRICT` — a committed schema with job history cannot be deleted out from under its audit trail.
- **Money/decimals.** None in app.db. Numeric business values are DuckDB's problem.

### 3.1 Entity relationships

```
users ──┬─< events                         (actor; nullable for system/agent)
        ├─< master_schemas ──< master_fields ──┐
        ├─< input_schemas  ──< input_fields    │
        │        │                             │
        │        └──< mappings >───────────────┘   (one row per master field
        │                                           per input schema)
        └─< jobs

inbox_files ──> input_schemas       (resolved match, nullable)
inbox_files ──< jobs                (the file that triggered the run)

input_schemas ──< jobs ──┬─< job_events        (the timeline)
                         ├─< ai_interventions ──> job_overrides
                         └─< jobs               (parent_job_id, rerun lineage)

default_settings                    (standalone singleton row: global policy)
```

Read the mapping join as: `input_schemas` × `master_fields` → `mappings`. A master schema with 38 fields, mapped from 3 vendors, is 3 × 38 = 114 `mappings` rows — that's the table the Schema Studio's centerpiece grid renders.

---

### 3.2 `users`

**Purpose.** Identity for attribution in the audit trail and `created_by` columns. Real auth is a deliberate cut (§6) — the demo seeds one row and the UI shows a user chip — but every mutation still attributes to a user id, so the audit trail is real even though the login isn't.

```sql
CREATE TABLE users (
  id             INTEGER PRIMARY KEY,
  email          TEXT    NOT NULL UNIQUE,
  display_name   TEXT,
  company_domain TEXT    NOT NULL,          -- derived from email at insert
  created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
```

| Column | Type | Key / constraint | Example | Notes |
|---|---|---|---|---|
| `id` | INTEGER | PK | `1` | Referenced by `events.actor_user_id`, all `created_by` columns |
| `email` | TEXT | UNIQUE, NOT NULL | `'sajil@dell.com'` | Login identity |
| `display_name` | TEXT | nullable | `'Sajil Awale'` | Feed rendering; falls back to email local-part |
| `company_domain` | TEXT | NOT NULL | `'dell.com'` | Split from email at insert. Present so multi-tenant scoping is a `WHERE`, not a refactor; not enforced in the demo |
| `created_at` | TEXT | NOT NULL, ISO-8601 | `'2026-08-17T08:15:00Z'` | |

### 3.3 `default_settings`

**Purpose.** The global autonomy dial (§2.4) — and only that. One row, `id` pinned to `1` by CHECK, one typed column per knob, so each setting carries its own enum and default in the DDL. The filesystem roots are not here: they're deployment config in `core/config.py`, and §5's sandbox policy is written against those same literal paths.

```sql
CREATE TABLE default_settings (
  id           INTEGER PRIMARY KEY CHECK (id = 1),   -- singleton row
  autonomy     TEXT    NOT NULL DEFAULT 'review'
                 CHECK (autonomy IN ('manual','review','auto')),
  retry_budget INTEGER NOT NULL DEFAULT 2 CHECK (retry_budget >= 0),
  updated_at   TEXT    NOT NULL,
  updated_by   INTEGER REFERENCES users(id)
);
```

| Column | Type | Key / constraint | Example | Notes |
|---|---|---|---|---|
| `id` | INTEGER | PK, `CHECK (id = 1)` | `1` | Singleton: seeded at first run, only ever updated |
| `autonomy` | TEXT | enum(3), NOT NULL | `'review'` | Global mode: `manual` \| `review` \| `auto` |
| `retry_budget` | INTEGER | NOT NULL, `>= 0` | `2` | Attempts per issue key when autonomy is `auto`; `0` = no AI fixes |
| `updated_at` | TEXT | NOT NULL, ISO-8601 | `'2026-08-17T09:12:44Z'` | Last change to either knob; per-knob history is `events` |
| `updated_by` | INTEGER | FK → users | `1` | Who last turned the dial |

**Resolution order for autonomy:** `jobs.autonomy_mode` (per-run) → `input_schemas.autonomy_override` (per-schema) → `default_settings.autonomy` (global). The first non-null wins; the job row always stores the *resolved* value so history can't be rewritten by later dial changes.

### 3.4 `events`

**Purpose.** One table serving two spec requirements — the Inbox activity feed and the audit trail. Every mutating API request and every agent tool call writes exactly one row from middleware (§4). Feed cards are `events` rows joined to their object; audit export is `SELECT * FROM events ORDER BY ts`.

```sql
CREATE TABLE events (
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
  object_id      INTEGER,                        -- NULL for session-level events
  summary        TEXT    NOT NULL,               -- pre-rendered one-liner for the feed
  detail_json    TEXT,                           -- diff payload, error excerpt, params
  request_id     TEXT                            -- correlates the rows of one request
);
```

| Column | Type | Constraint | Example | Notes |
|---|---|---|---|---|
| `ts` | TEXT | NOT NULL | `'2026-08-17T09:41:14Z'` | Feed sorts on this DESC |
| `actor` | TEXT | enum(3) | `'agent'` | `user` \| `agent` \| `system` (scheduler, budget manager) |
| `actor_user_id` | INTEGER | FK → users | `1` / `NULL` | Non-null iff `actor='user'` |
| `actor_detail` | TEXT | nullable | `'fix-it'` | Which sub-agent: `triage` \| `schema-draft` \| `fix-it` |
| `verb` | TEXT | enum, see §3.14 | `'fixed'` | `created` \| `edited` \| `committed` \| `deleted` \| `ran` \| `paused` \| `resumed` \| `fixed` \| `proposed` \| `interrupted` \| `matched` \| `login` \| `logout` |
| `object_type` | TEXT | enum | `'mapping'` | `master_schema` \| `input_schema` \| `mapping` \| `field` \| `job` \| `file` \| `session` \| `settings` |
| `object_id` | INTEGER | nullable | `417` | Not a declared FK — it's polymorphic across seven tables; integrity is enforced by the service layer |
| `summary` | TEXT | NOT NULL | `'agent rewrote mapping dob on acme_claims_42_v3'` | Written at insert so the feed renders without parsing JSON or joining five tables |
| `detail_json` | TEXT | nullable JSON | `{"old":"TO_DATE(dob_raw,'MMDDYYYY')","new":"strptime(dob_raw,'%m%d%Y')::DATE","issue_key":"validate:dob:regex_fail"}` | The diff card's contents |
| `request_id` | TEXT | nullable | `'req_8f2a1c'` | One HTTP request can emit several events; this groups them (and groups an agent tool-call chain) |

The `audit` feed card in §2.1 is a collapsed group of consecutive rows sharing `object_type`/`object_id`.

### 3.5 `inbox_files`

**Purpose.** The record of every file the system has been pointed at, and how each one got identified. `POST /inbox/add` (§4) writes one row per file — for the single file the user picked, or for every file in the folder they picked. Files are referenced where they lie and never copied, so a row is a pointer to something the system does not own. Also the dedupe guard and the sample-file registry that `POST /schemas/input/draft-from-file {file_id}` resolves against.

```sql
CREATE TABLE inbox_files (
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
  match_confidence  REAL,                      -- 0.0–1.0, agent-set
  input_schema_id   INTEGER REFERENCES input_schemas(id) ON DELETE SET NULL
);
CREATE UNIQUE INDEX ux_inbox_hash ON inbox_files(content_hash);
```

| Column | Example | Notes |
|---|---|---|
| `path` | `'/data/inbox/acme_claims_0817.txt'` | Absolute, wherever the user pointed the picker. Nothing is copied there and nothing is ever moved away — the row references a file the system does not own |
| `content_hash` | `'9f86d081884c7d65…'` | sha256 of file bytes. UNIQUE ⇒ re-adding the same bytes is caught at insert. A single-file add writes `status='duplicate'` instead, and that card offers **Run anyway**, which starts a fresh job against the existing row — the same file, a second run. A folder add counts the collision and skips it, so pointing at the same folder next week ingests only what is new |
| `size_bytes` | `1048576` | |
| `fingerprint_json` | `{"ext":"txt","delimiter":"\t","ncols":42,"has_header":true,"row_width":null,"encoding":"utf-8","header_hash":"a13f…","first_row_len":318}` | The deterministic sniff of the first KB. `header_hash` is the normalized (lowercased, sorted) column-name set, hashed together with the layout the file has to be read under — the delimiter for delimited text, `parquet` for parquet. It is the **structure** factor of the matcher's three-factor check, and `ext` derives the **format** factor. The layout belongs in the hash because column names alone do not say how to get the columns back out of the file: a pipe extract and a comma one with identical headers are two structures, and reading either with the other's settings yields a single column of garbage |
| `sample_path` | `'/data/samples/17_head.txt'` | Written into the sandbox-readable `/data/samples`, which is the *only* input path the OpenShell policy (§5) grants the agent |
| `status` | `'matched'` | `received` → `fingerprinted` → then one of `matched` (exactly one committed schema agreed on both pattern and structure) / `drafting` (triage said no match, schema-draft running) / `needs_review` (draft ready, awaiting human) / `duplicate` / `rejected` (unreadable, zero rows) |
| `match_method` | `'pattern+structure'` | `pattern+structure` = deterministic, no LLM involved. `agent` = triage sub-agent resolved an ambiguous case. `human` = resolved from the feed card |
| `match_confidence` | `0.94` / `NULL` | Null for deterministic matches — they're not probabilistic, and showing "100%" next to a regex match overclaims |
| `input_schema_id` | `7` | The schema this file was ultimately run against |

### 3.6 `master_schemas`

**Purpose.** The company's target output format — one row per canonical dataset ("claims", "eligibility", "provider roster"). Every input schema maps *into* one of these. Only `committed` masters are selectable as a mapping target.

```sql
CREATE TABLE master_schemas (
  id           INTEGER PRIMARY KEY,
  name         TEXT    NOT NULL,
  description  TEXT,
  status       TEXT    NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','committed')),
  created_by   INTEGER REFERENCES users(id),
  created_at   TEXT    NOT NULL,
  committed_at TEXT,                            -- NULL while draft
  committed_by INTEGER REFERENCES users(id)
);
CREATE UNIQUE INDEX ux_master_name_committed
  ON master_schemas(name) WHERE status = 'committed';
```

| Column | Example | Notes |
|---|---|---|
| `name` | `'claims_master'` | Human-chosen, snake_case by convention. The partial unique index allows any number of drafts named `claims_master` but only one committed one — exactly the constraint you want, and unenforceable with a plain `UNIQUE` |
| `description` | `'Canonical claims feed consumed by the warehouse'` | Fed to the schema-draft agent as context when it picks a target master |
| `status` | `'committed'` | `draft` (editable, not selectable as a target) → `committed` (frozen; edits go through a new version) |
| `committed_at` / `committed_by` | `'2026-08-17T08:40:00Z'`, `1` | Non-null iff committed. The invariant `(status='committed') = (committed_at IS NOT NULL)` is enforced in the commit service |

### 3.7 `master_fields`

**Purpose.** The field list of a target format: name, meaning, type, validation regex, required-or-not. This table drives three UI surfaces — the master-schema editor, the *rows* of the Schema Studio mapping grid, and the VALIDATE step's per-field regex checks.

```sql
CREATE TABLE master_fields (
  id               INTEGER PRIMARY KEY,
  master_schema_id INTEGER NOT NULL REFERENCES master_schemas(id) ON DELETE CASCADE,
  ord              INTEGER NOT NULL,            -- 1-based output column order
  name             TEXT    NOT NULL,
  description      TEXT,
  dtype            TEXT    NOT NULL DEFAULT 'VARCHAR',   -- DuckDB type name
  regex            TEXT,                        -- validation pattern, NULL = no check
  required         INTEGER NOT NULL DEFAULT 0 CHECK (required IN (0,1)),
  example_value    TEXT,
  UNIQUE (master_schema_id, name),
  UNIQUE (master_schema_id, ord)
);
```

| Column | Type | Example values | Notes |
|---|---|---|---|
| `ord` | INTEGER | `1`, `2`, `3` | Column order in the exported parquet. `UNIQUE(schema,ord)` means reordering is a transactional swap — do it inside one `BEGIN` or the constraint bites |
| `name` | TEXT | `'member_id'`, `'full_name'`, `'dob'`, `'claim_amount'` | Becomes the output column name and the `AS <alias>` in the generated MAP SELECT, so it must be a legal SQL identifier |
| `description` | TEXT | `'Patient date of birth, ISO-8601'` | Not decoration — it's the highest-signal context the schema-draft agent gets for guessing which input column maps here |
| `dtype` | TEXT | `'VARCHAR'`, `'DATE'`, `'BIGINT'`, `'DECIMAL(12,2)'`, `'BOOLEAN'` | A DuckDB type name, used verbatim in the export cast. Keeping the vocabulary DuckDB's own means no type-mapping layer |
| `regex` | TEXT | `'^\d{4}-\d{2}-\d{2}$'`, `'^[A-Z]{2}\d{7}$'`, `NULL` | Applied by VALIDATE as `regexp_matches(CAST(col AS VARCHAR), regex)`. Null = presence-only checking |
| `required` | INTEGER | `1` / `0` | Two effects: commit is blocked while a required field is unmapped and unwaived (§2.2), and VALIDATE also fails required fields on NULL, not just on regex mismatch |
| `example_value` | TEXT | `'1985-03-14'` | Shown in the editor and passed to the agent; makes the difference between a right and a wrong date-format guess |

Example rows for `claims_master` (id 3):

| id | ord | name | dtype | regex | required |
|---|---|---|---|---|---|
| 41 | 1 | `member_id` | `VARCHAR` | `^[A-Z]{2}\d{7}$` | 1 |
| 42 | 2 | `full_name` | `VARCHAR` | `^[A-Za-z ,.'-]{2,80}$` | 1 |
| 43 | 3 | `dob` | `DATE` | `^\d{4}-\d{2}-\d{2}$` | 1 |
| 44 | 4 | `claim_amount` | `DECIMAL(12,2)` | `NULL` | 1 |
| 45 | 5 | `plan_code` | `VARCHAR` | `NULL` | 0 |

### 3.8 `input_schemas`

**Purpose.** One row per *(vendor, target master, file structure, version)* — how to read one vendor's file and which master format it becomes. This is the row the matcher tests a new file against, the row Schema Studio edits, and the row a job points at. The system-generated `system_name` is the identity users see everywhere.

```sql
CREATE TABLE input_schemas (
  id                    INTEGER PRIMARY KEY,
  system_name           TEXT    UNIQUE,         -- NULL until commit
  vendor                TEXT    NOT NULL,
  master_schema_id      INTEGER NOT NULL REFERENCES master_schemas(id) ON DELETE RESTRICT,
  version               INTEGER NOT NULL DEFAULT 1,
  status                TEXT    NOT NULL DEFAULT 'draft'
                          CHECK (status IN ('draft','committed','archived')),
  file_format           TEXT    NOT NULL CHECK (file_format IN ('csv','parquet','fixed')),
  delimiter             TEXT,                   -- csv only
  quote_char            TEXT,                   -- csv only
  has_header            INTEGER DEFAULT 1 CHECK (has_header IN (0,1)),
  skip_rows             INTEGER NOT NULL DEFAULT 0,
  encoding              TEXT    NOT NULL DEFAULT 'utf-8',
  row_width             INTEGER,                -- fixed only
  ncols                 INTEGER,                -- csv/parquet
  structure_fingerprint TEXT,                   -- header_hash or width signature
  filename_patterns_json TEXT,                  -- {"patterns": [regex, ...]}, matcher's first factor
  precondition_sql      TEXT,                   -- bare WHERE expression
  autonomy_override     TEXT,                   -- NULL | 'manual' | 'review' | 'auto:N'
  source_file_id        INTEGER REFERENCES inbox_files(id) ON DELETE SET NULL,
  created_by            INTEGER REFERENCES users(id),
  created_at            TEXT    NOT NULL,
  committed_at          TEXT,
  committed_by          INTEGER REFERENCES users(id),
  UNIQUE (vendor, master_schema_id, structure_fingerprint, version)
);
```

| Column | Type | Example | Notes |
|---|---|---|---|
| `system_name` | TEXT | `'acme_claims_42_v3'` | Generated at commit as `<vendor>_<master>_<ncols\|width>_v<n>`. NULL while draft — a draft has no stable identity yet, and `UNIQUE` in SQLite permits multiple NULLs, so this works without a sentinel |
| `vendor` | TEXT | `'acme'` | Lowercased slug, agent-guessed from filename/header, human-confirmed |
| `master_schema_id` | INTEGER | `3` | FK → `master_schemas`. `RESTRICT`: a master with input schemas pointing at it can't be deleted |
| `version` | INTEGER | `3` | Bumped per the rule below |
| `status` | TEXT | `'committed'` | `draft` (Schema Studio work-in-progress; saved partial state re-renders as an in-progress feed card) → `committed` (the matcher will match against it, jobs may run it) → `archived` (superseded by a higher version; retained because old jobs reference it) |
| `file_format` | TEXT | `'csv'` | `csv` (any delimited text), `parquet`, `fixed` (fixed-width). The matcher's **format** factor. It is now a second line of defence rather than the only one — the header hash covers the read layout, so a parquet feed and a CSV feed of the same columns already differ structurally — but it stays because a loose pattern plus a binary file handed to `read_csv` is a failure worth two independent checks |
| `delimiter` | TEXT | `','`, `'\|'`, `'\t'` | Stored as the literal character. NULL for parquet/fixed. **This is the field the sabotaged demo file gets wrong** — metadata says `\|`, file is TAB — and the field `fix-it` patches on attempt 1 (§2.3) |
| `quote_char` | TEXT | `'"'`, `NULL` | Passed to `read_csv` |
| `has_header` | INTEGER | `1` | Whether row 1 is names, not data |
| `skip_rows` | INTEGER | `0`, `2` | Preamble lines discarded before the header |
| `encoding` | TEXT | `'utf-8'`, `'latin-1'` | `latin-1` is the realistic failure mode for legacy vendor extracts and a legitimate second thing `fix-it` can patch |
| `row_width` | INTEGER | `318` / `NULL` | Total record length; non-null iff `file_format='fixed'` |
| `ncols` | INTEGER | `42` / `NULL` | Column count; non-null for csv/parquet. Feeds `system_name` and the versioning tuple |
| `structure_fingerprint` | TEXT | `'hdr:a13f8c2e'` or `'fw:318'` | Normalized header-set-and-layout hash (csv/parquet) or width signature (fixed). The matcher's **structural** factor, and the third element of the versioning tuple — a vendor that changes its column set, its delimiter, or its format gets a genuinely new lineage, not a version bump. Each of those changes how the file must be read, and two schemas that read files differently have to be able to be live at once |
| `filename_patterns_json` | TEXT | `{"patterns": ["^acme_claims_\d+\.csv$", "^acme_claims_\d+-\d+-\d+\.csv$"]}` | A **list** of regexes, agent-suggested with a live tester in the UI. The matcher's **naming** factor: a file matches the schema when *any* pattern matches. All three factors must agree for a deterministic match. A list rather than one regex because one feed answers to several names over its life — a vendor renames `acme_claims_0817.csv` to `acme_claims_2026-08-21.csv` and both conventions run in parallel for a while. Widening one regex by alternation says the same thing far less legibly, and cannot be edited a line at a time. A committed schema may not have the list emptied: it would stay live and claim nothing |
| `precondition_sql` | TEXT | `"status_cd <> 'VOID' AND paid_amt > 0"` | A bare WHERE expression (no `WHERE` keyword) over *input* field names, applied as a filtered view. Syntax-checked through DuckDB before it can be saved |
| `autonomy_override` | TEXT | `'auto:2'`, `'review'`, `NULL` | Per-schema policy. `auto:N` encodes mode and budget in one token; parsed at job creation into `jobs.autonomy_mode` + `jobs.retry_budget`. NULL ⇒ inherit global |
| `source_file_id` | INTEGER | `17` | Which dropped file the draft was generated from — the sample the Studio's left panel renders, and the provenance line for "where did this schema come from" |

**Teaching a schema a name (§3.5's `match_method='human'`).** A file whose structure a committed schema already reads, but whose name no pattern recognises, is attached by hand from the Ingest list or the Schemas queue. The structural factor is still required — a human may correct a name, never declare that a pipe file is readable by a comma schema — and attaching optionally appends the file's generalised name to `filename_patterns_json`, after which the same commit-time rematch that runs on commit sweeps up everything else waiting under that convention. Appending a pattern does **not** send a committed schema back to draft: it changes which files the schema claims, not how any file is read, and a revert would un-claim every file the schema already handles. Only a value that actually changes *how a file is read* — delimiter, encoding, header, format — does that.

**Versioning rule on commit.** Look up committed rows matching `(vendor, master_schema_id, structure_fingerprint)`. If any exist, `version = MAX(version) + 1` and the previous holder moves to `status='archived'`; otherwise `version = 1`. Then `system_name` is generated. The 4-column `UNIQUE` makes a concurrent double-commit fail loudly rather than mint two `v3`s.

### 3.9 `input_fields`

**Purpose.** The source file's column list — the vocabulary that mapping expressions and preconditions are written against. For fixed-width files, also the slicing instructions.

```sql
CREATE TABLE input_fields (
  id                INTEGER PRIMARY KEY,
  input_schema_id   INTEGER NOT NULL REFERENCES input_schemas(id) ON DELETE CASCADE,
  ord               INTEGER NOT NULL,
  name              TEXT    NOT NULL,
  dtype_guess       TEXT    NOT NULL DEFAULT 'VARCHAR',
  width             INTEGER,                    -- fixed only
  sample_values_json TEXT,                      -- JSON array of ≤3 strings
  confidence        TEXT CHECK (confidence IS NULL OR confidence IN ('high','med','low')),
  UNIQUE (input_schema_id, name),
  UNIQUE (input_schema_id, ord)
);
```

| Column | Example | Notes |
|---|---|---|
| `ord` | `1`…`42` | Source column position. For `fixed`, cumulative `width` over `ord` gives the substring offsets — which is why the ord uniqueness matters more here than cosmetically |
| `name` | `'f_name'`, `'l_name'`, `'dob_raw'`, `'paid_amt'` | From the header row, or agent-invented (`col_07`) when headerless. Must be a legal DuckDB identifier since expressions reference it directly |
| `dtype_guess` | `'VARCHAR'`, `'BIGINT'`, `'DOUBLE'` | Deliberately conservative — import reads everything as VARCHAR and lets mapping expressions do the casting, so a wrong guess is cosmetic rather than fatal. Shown in the field-listing table |
| `width` | `12` / `NULL` | Non-null iff `file_format='fixed'`; `SUM(width)` should equal `input_schemas.row_width` (checked at commit) |
| `sample_values_json` | `["JOHN","MARY","ROBERT"]` | Pulled from the sample at draft time. Powers the sample-values column and travels in the agent's context — three real values are worth more than any type annotation |
| `confidence` | `'low'` | Agent's certainty about this column's identity; drives the 🟢/🟡/🔴 badge and whether the section auto-expands |

### 3.10 `mappings`

**Purpose.** The heart of the product: one DuckDB SQL expression per master field per input schema. The MAP step builds its `SELECT` directly from these rows; the Schema Studio grid is a 1:1 render of them.

```sql
CREATE TABLE mappings (
  id              INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id) ON DELETE CASCADE,
  master_field_id INTEGER NOT NULL REFERENCES master_fields(id) ON DELETE RESTRICT,
  expression_sql  TEXT,                         -- NULL = unmapped
  confidence      TEXT CHECK (confidence IS NULL OR confidence IN ('high','med','low')),
  source          TEXT NOT NULL DEFAULT 'agent' CHECK (source IN ('agent','user')),
  syntax_ok       INTEGER CHECK (syntax_ok IS NULL OR syntax_ok IN (0,1)),
  waived          INTEGER NOT NULL DEFAULT 0 CHECK (waived IN (0,1)),
  last_edited_by  INTEGER REFERENCES users(id),
  last_edited_at  TEXT,
  UNIQUE (input_schema_id, master_field_id)
);
```

| Column | Type | Example | Notes |
|---|---|---|---|
| `master_field_id` | INTEGER | `43` | With `input_schema_id`, the composite natural key. `UNIQUE` makes the grid's save an upsert and structurally prevents two expressions racing for one output column |
| `expression_sql` | TEXT | `"CONCAT(INITCAP(f_name),' ',INITCAP(l_name))"`, `"TRY_CAST(REPLACE(paid_amt,'$','') AS DECIMAL(12,2))"`, `"strptime(dob_raw,'%m%d%Y')::DATE"`, `"'ACME'"` (constant), `NULL` (unmapped) | A DuckDB scalar expression over `input_fields.name`. Never a full statement — the engine wraps it as `<expr> AS <master_field.name>` |
| `confidence` | TEXT | `'high'` | Agent-set at draft; the badge in the grid. Any expression that fails DuckDB `PREPARE` is force-demoted to `low` with a `TODO` body rather than stored as silently broken SQL (§4) |
| `source` | TEXT | `'agent'` \| `'user'` | Flips to `user` on any human edit; this is what makes "🤖 2 self-corrections" and the human-vs-agent authorship story countable |
| `syntax_ok` | INTEGER | `1` / `0` / `NULL` | Cached result of the last DuckDB check, so the grid renders ✓/✗ without re-checking 38 expressions on every page load. NULL = never checked |
| `waived` | INTEGER | `0` / `1` | Explicit human decision to commit with a required field unmapped (§2.2). Separating "not done yet" (`expression_sql IS NULL, waived=0`) from "intentionally empty" (`waived=1`) is what lets commit be blocked safely |
| `last_edited_by` / `last_edited_at` | | `1`, `'2026-08-17T09:12:44Z'` | NULL `last_edited_by` + `source='agent'` = never touched by a human |

**Commit gate.** `COUNT(*) = 0` for: master fields of the target schema where `required=1` and no mapping row exists with (`expression_sql IS NOT NULL AND syntax_ok=1`) or `waived=1`.

### 3.11 `jobs`

**Purpose.** One row per execution attempt. Holds the resolved policy (never a pointer to live settings), the counters the cards display, and the rerun lineage. A job is append-only in spirit: reruns create children, never overwrite.

```sql
CREATE TABLE jobs (
  id              INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id) ON DELETE RESTRICT,
  inbox_file_id   INTEGER REFERENCES inbox_files(id) ON DELETE SET NULL,
  parent_job_id   INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
  input_path      TEXT    NOT NULL,
  output_dir      TEXT    NOT NULL,
  status          TEXT    NOT NULL CHECK (status IN
                    ('scheduled','queued','running','paused',
                     'interrupted','finished','failed','cancelled')),
  current_step    TEXT    CHECK (current_step IS NULL OR current_step IN
                    ('import','precondition','map','validate','export')),
  current_field   TEXT,                         -- master field name during map/validate
  autonomy_mode   TEXT    NOT NULL CHECK (autonomy_mode IN ('manual','review','auto')),
  retry_budget    INTEGER NOT NULL DEFAULT 1,   -- per issue key; 0 = no AI
  rows_in         INTEGER,
  rows_kept       INTEGER,
  rows_out        INTEGER,
  error_summary   TEXT,
  scheduled_for   TEXT,
  started_at      TEXT,
  finished_at     TEXT,
  created_by      INTEGER REFERENCES users(id),
  created_at      TEXT    NOT NULL
);
```

| Column | Example | Notes |
|---|---|---|
| `input_schema_id` | `7` | Always a *committed* schema (enforced at job creation), except for `Run test on sample` dry-runs |
| `inbox_file_id` | `17` / `NULL` | NULL for manual/scheduled runs against a path. Non-null = this run was triggered by an arrival, which is the drop→run story |
| `parent_job_id` | `NULL` / `93` | Set on rerun. The child gets a fresh `output_dir`, so nothing is ever overwritten and the lineage is walkable |
| `input_path` | `'/data/inbox/acme_claims_0817.txt'` | Snapshotted — the inbox file may be archived away later |
| `output_dir` | `'/data/runs/94'` | Always `<runs_root>/<job_id>`, created at start. Contains `output.parquet`, `sample.csv`, `work.duckdb`, `run.log` |
| `status` | `'interrupted'` | `scheduled` (waiting for `scheduled_for`) → `queued` → `running` → terminal `finished` / `failed` (unrecoverable, e.g. file vanished) / `cancelled`; or the resumable states `paused` (human hit pause; stops between steps) and `interrupted` (retry budget exhausted — §2.4). Only `paused`/`interrupted`/`scheduled` accept config edits |
| `current_step` | `'validate'` | Persisted so `Resume` continues from the failed step rather than restarting. With `current_field`, powers "mapping 12/38 fields" |
| `current_field` | `'dob'` | Which master field MAP/VALIDATE is on |
| `autonomy_mode` | `'auto'` | The **resolved** value at creation time (job → schema → global). Copied, not referenced, so turning the dial mid-demo can't retroactively rewrite what a finished job was allowed to do |
| `retry_budget` | `2` | Attempts allowed *per issue key*, not per job. `0` = interrupt on the first issue — the "No AI" position, and the setting that produces the human-fix demo beat |
| `rows_in` / `rows_kept` / `rows_out` | `12003` / `11204` / `11204` | Post-import / post-precondition / exported. Three counters, not two, because "where did my rows go" is the first question anyone asks and precondition is usually the answer |
| `error_summary` | `'dob: 214/11204 rows fail ^\d{4}-\d{2}-\d{2}$'` | One sentence for the `job_interrupted` card; full detail lives in `job_events` |
| `scheduled_for` | `'2026-08-18T02:00:00Z'` / `NULL` | Non-null iff created as scheduled |

### 3.12 `job_events`

**Purpose.** The append-only event log of one run. The Job Timeline (§2.3) renders straight from this table, in order, with no aggregation — and the same rows stream over the WebSocket as they're written, so the live view and the reload view are the same code path.

```sql
CREATE TABLE job_events (
  id           INTEGER PRIMARY KEY,
  job_id       INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  seq          INTEGER NOT NULL,                -- 1-based, monotonic within job
  ts           TEXT    NOT NULL,
  kind         TEXT    NOT NULL CHECK (kind IN
                 ('step_start','step_ok','error','ai_proposal','ai_fix',
                  'human_fix','pause','resume','interrupt','export','info')),
  step         TEXT    CHECK (step IS NULL OR step IN
                 ('import','precondition','map','validate','export')),
  field_name   TEXT,
  message      TEXT    NOT NULL,                -- the timeline's one-liner
  payload_json TEXT,
  UNIQUE (job_id, seq)
);
```

| Column | Example | Notes |
|---|---|---|
| `seq` | `1`, `2`, `3`… | Explicit ordering. Two events inside the same second are common at DuckDB speed, and `ORDER BY ts` would render them scrambled |
| `kind` | `'ai_fix'` | Chooses the timeline glyph: `step_start` ▶, `step_ok` ✔, `error` ⚠, `ai_proposal`/`ai_fix` 🤖, `human_fix` ✎, `interrupt` ⛔, `export` 📦 |
| `step` | `'validate'` | NULL for job-level events (pause, resume) |
| `field_name` | `'dob'` | Which master field, during map/validate |
| `message` | `'Validation failed — dob: 214/11,204 rows fail ^\d{4}-\d{2}-\d{2}$'` | Pre-rendered at write time; the frontend never formats |
| `payload_json` | `{"rows_failed":214,"rows_checked":11204,"regex":"^\\d{4}-\\d{2}-\\d{2}$","offending":["03141985","12/25/1990","19850314"],"intervention_id":31}` | The expandable card's body. On 🤖 rows, `intervention_id` links to the diff in `ai_interventions` |

Timeline rows 1–9 of the sabotaged demo file, as stored:

| seq | kind | step | message |
|---|---|---|---|
| 1 | `step_start` | import | `Import started — acme_claims_0817.txt (12,003 rows expected)` |
| 2 | `error` | import | `Import failed — delimiter mismatch (metadata: "\|", detected: TAB)` |
| 3 | `ai_fix` | import | `Fix attempt 1/2 · patched file metadata` |
| 4 | `step_ok` | import | `Import OK on retry — 12,003 rows` |
| 5 | `step_ok` | precondition | `Precondition — 11,204 rows retained` |
| 6 | `error` | validate | `Validation failed — dob: 214/11,204 rows fail …` |
| 7 | `ai_fix` | validate | `Fix attempt 1/2 · rewrote mapping` |
| 8 | `step_ok` | validate | `Validation passed` |
| 9 | `export` | export | `Export complete → /data/runs/93/output.parquet` |

### 3.13 `ai_interventions` and `job_overrides`

**Purpose (`ai_interventions`).** The agent's complete record: what it was asked, what it saw, what it changed, whether it worked. Three jobs at once — it renders the diff cards, it *is* the durable retry-budget ledger, and it's the audit answer to "what did the AI do to my data".

```sql
CREATE TABLE ai_interventions (
  id            INTEGER PRIMARY KEY,
  job_id        INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  issue_key     TEXT    NOT NULL,               -- (step, field?, error_class)
  step          TEXT    NOT NULL,
  field_name    TEXT,
  error_class   TEXT    NOT NULL,
  attempt_no    INTEGER NOT NULL,               -- 1-based within issue_key
  target_type   TEXT    NOT NULL CHECK (target_type IN ('metadata','mapping','precondition')),
  target_id     TEXT    NOT NULL,               -- 'input_schemas.delimiter' | 'mappings.43'
  old_value     TEXT,
  new_value     TEXT,
  rationale     TEXT,                           -- agent's one-line reason
  evidence_json TEXT,                           -- exactly what context it was given
  proposal_path TEXT,                           -- /data/proposals/<uuid>.json
  outcome       TEXT    NOT NULL CHECK (outcome IN
                  ('proposed','applied','fixed','failed','reverted','rejected')),
  applied_by    INTEGER REFERENCES users(id),   -- non-null when a human clicked Apply
  ts            TEXT    NOT NULL,
  UNIQUE (job_id, issue_key, attempt_no)
);
```

| Column | Example | Notes |
|---|---|---|
| `issue_key` | `'validate:dob:regex_fail'`, `'import::delimiter_mismatch'` | `<step>:<field or empty>:<error_class>` — **the budget-reset unit** (§2.4). Composed deterministically by the backend so the same failure always keys the same, and a different failure always keys differently |
| `error_class` | `'regex_fail'`, `'delimiter_mismatch'`, `'cast_error'`, `'encoding_error'`, `'sql_syntax'`, `'null_in_required'` | A small closed vocabulary the engine assigns from the exception; the third component of the key. Also what makes the budget rule legible instead of magic |
| `attempt_no` | `1`, `2` | Within this issue key only. Rendered as "Fix attempt 1/2" |
| `target_type` / `target_id` | `'mapping'` / `'mappings.43'` | What the patch touches. `metadata` targets are `input_schemas.<column>`; `mapping` targets are `mappings.<master_field_id>`. A string rather than an FK because the target spans tables — validated against an allowlist before apply |
| `old_value` / `new_value` | `"TO_DATE(dob_raw,'MMDDYYYY')"` → `"strptime(dob_raw,'%m%d%Y')::DATE"` | The two sides of the diff card. `old_value` is captured *before* apply, which is what makes `Revert & edit` possible without replaying anything |
| `rationale` | `'Source dates are MMDDYYYY with no separators; TO_DATE expects a parseable literal.'` | Shown under the diff |
| `evidence_json` | `{"error_excerpt":"…","offending_output":["…"],"raw_input":["03141985"],"sample_rows":3,"prompt_template":"fix_issue.v2"}` | Reproducibility: the exact context handed across the bridge, including which prompt-template version produced it. This is the row that lets you explain a bad fix at the venue |
| `proposal_path` | `'/data/proposals/8f2a1c.json'` | The file the sandbox wrote — the only channel the agent has (§5) |
| `outcome` | `'fixed'` | `proposed` (review-first: written, awaiting a human click) → `applied` (patch written to `job_overrides`) → `fixed` (step re-ran green) or `failed` (still broken; **this row decrements the budget**); or `rejected` (human declined), `reverted` (human undid a successful fix) |
| `applied_by` | `1` / `NULL` | Non-null ⇒ a human authorized it (review-first). NULL + `outcome='fixed'` ⇒ autopilot |

**Durable budget accounting.** `consumed(issue_key) = COUNT(*) WHERE job_id=? AND issue_key=? AND outcome='failed'`. The in-memory `budgets` dict in §4 is a cache over this query, so a backend restart mid-run doesn't hand the agent a fresh budget — the ledger is in the DB, and the rule ("new key ⇒ new budget; only repeated failures on the same key burn it") is a `GROUP BY`, not a heuristic.

**Purpose (`job_overrides`).** The invariant that makes autopilot safe to demo: **a fix applies to the run, never to the committed schema.** The engine reads its effective config as committed-schema values overlaid with this job's overrides. A good fix can later be *promoted* into the schema — an explicit, audited human action that bumps the version.

```sql
CREATE TABLE job_overrides (
  id              INTEGER PRIMARY KEY,
  job_id          INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  target_type     TEXT    NOT NULL CHECK (target_type IN ('metadata','mapping','precondition')),
  target_id       TEXT    NOT NULL,
  value           TEXT,                          -- the effective value in this run
  source          TEXT    NOT NULL CHECK (source IN ('agent','user')),
  intervention_id INTEGER REFERENCES ai_interventions(id) ON DELETE SET NULL,
  created_at      TEXT    NOT NULL,
  UNIQUE (job_id, target_type, target_id)
);
```

| Column | Example | Notes |
|---|---|---|
| `target_type` / `target_id` | `'metadata'` / `'input_schemas.delimiter'` | Same addressing vocabulary as `ai_interventions` |
| `value` | `'\t'` | The value the engine uses for this run instead of the schema's |
| `source` | `'agent'` \| `'user'` | A human fix from the Interrupted panel writes here too — same mechanism, so `Resume` doesn't care who fixed it |
| `intervention_id` | `30` / `NULL` | Provenance back to the diff card; NULL for direct human edits |
| `UNIQUE(job, type, target)` | | Upsert-latest: one effective value per target. History isn't lost — it's in `ai_interventions` and `job_events` |

### 3.14 Enum catalogue

Every constrained-vocabulary column in one place, since these strings appear in agent JSON, API payloads, and UI switches alike:

| Column | Values |
|---|---|
| `events.actor` | `user` · `agent` · `system` |
| `events.verb` | `created` · `edited` · `committed` · `deleted` · `ran` · `paused` · `resumed` · `fixed` · `proposed` · `interrupted` · `matched` · `login` · `logout` |
| `events.object_type` | `master_schema` · `input_schema` · `mapping` · `field` · `job` · `file` · `session` · `settings` |
| `inbox_files.status` | `received` · `fingerprinted` · `matched` · `drafting` · `needs_review` · `duplicate` · `rejected` |
| `inbox_files.match_method` | `pattern+structure` · `agent` · `human` · `none` |
| `master_schemas.status`, `input_schemas.status` | `draft` · `committed` (· `archived`, input only) |
| `input_schemas.file_format` | `csv` · `parquet` · `fixed` |
| `*.confidence` | `high` · `med` · `low` |
| `jobs.status` | `scheduled` · `queued` · `running` · `paused` · `interrupted` · `finished` · `failed` · `cancelled` |
| `jobs.current_step`, `job_events.step` | `import` · `precondition` · `map` · `validate` · `export` |
| `jobs.autonomy_mode`, `default_settings.autonomy` | `manual` · `review` · `auto` |
| `job_events.kind` | `step_start` · `step_ok` · `error` · `ai_proposal` · `ai_fix` · `human_fix` · `pause` · `resume` · `interrupt` · `export` · `info` |
| `ai_interventions.target_type`, `job_overrides.target_type` | `metadata` · `mapping` · `precondition` |
| `ai_interventions.error_class` | `delimiter_mismatch` · `encoding_error` · `column_count` · `cast_error` · `regex_fail` · `null_in_required` · `sql_syntax` · `unknown` |
| `ai_interventions.outcome` | `proposed` · `applied` · `fixed` · `failed` · `reverted` · `rejected` |
| `*.source` | `agent` · `user` |

### 3.15 Indexes

Beyond the PKs and the UNIQUE constraints above — sized for the queries the UI actually issues:

```sql
CREATE INDEX ix_events_ts          ON events(ts DESC);              -- feed page 1
CREATE INDEX ix_events_object      ON events(object_type, object_id, ts DESC);
CREATE INDEX ix_inbox_status       ON inbox_files(status, received_at DESC);
CREATE INDEX ix_input_schemas_live ON input_schemas(status, vendor);-- matcher's candidate scan
CREATE INDEX ix_mappings_schema    ON mappings(input_schema_id);    -- Studio grid load
CREATE INDEX ix_jobs_status        ON jobs(status, created_at DESC);-- job search + stat chips
CREATE INDEX ix_jobs_sched         ON jobs(scheduled_for) WHERE status = 'scheduled';
CREATE INDEX ix_job_events_job     ON job_events(job_id, seq);      -- timeline render
CREATE INDEX ix_interv_issue       ON ai_interventions(job_id, issue_key);  -- budget query
```

Also set `PRAGMA journal_mode = WAL` — the job workers, the scheduler, and the API all touch this DB concurrently, and WAL is the difference between that working and intermittent `database is locked` errors on stage.

### 3.16 Worked example: one sabotaged file, end to end

The rows written by demo file #3 (known vendor, wrong delimiter, bad date format, budget 2):

1. **`inbox_files`** id 17 — `path=/data/inbox/acme_claims_0817.txt`, `fingerprint_json.delimiter="\t"`, `status=matched`, `match_method=pattern+structure`, `input_schema_id=7`.
2. **`events`** — `system`/`matched`/`file`/17: *"acme_claims_0817.txt matched acme_claims_42_v3"*.
3. **`jobs`** id 93 — `input_schema_id=7`, `inbox_file_id=17`, `autonomy_mode=auto`, `retry_budget=2`, `output_dir=/data/runs/93`, `status=running`.
4. **`job_events`** seq 1–2 — import starts, then `error` with `error_class=delimiter_mismatch`; the engine composes `issue_key='import::delimiter_mismatch'`, queries `consumed=0 < 2`, and crosses the bridge.
5. **`ai_interventions`** id 30 — `attempt_no=1`, `target_type=metadata`, `target_id=input_schemas.delimiter`, `old_value='|'`, `new_value='\t'`, `outcome` walks `proposed`→`applied`→`fixed`.
6. **`job_overrides`** — `(93,'metadata','input_schemas.delimiter') = '\t'`, `source=agent`, `intervention_id=30`. **`input_schemas` row 7 is untouched** — the committed schema still says `|`.
7. **`job_events`** seq 3–5 — `ai_fix`, import OK (`rows_in=12003`), precondition (`rows_kept=11204`).
8. **`job_events`** seq 6 — `error`, `validate`, `dob`, `error_class=regex_fail`, payload carries 214/11,204 and three offending values. New issue key `validate:dob:regex_fail` ⇒ **fresh budget of 2**, independent of the import fix.
9. **`ai_interventions`** id 31 — `target_id=mappings.43`, the `TO_DATE` → `strptime` rewrite, `outcome=fixed`; **`job_overrides`** gets `(93,'mapping','mappings.43')`.
10. **`job_events`** seq 7–9 — `ai_fix`, validation passed, export. **`jobs`** 93 → `status=finished`, `rows_out=11204`, `finished_at` set.
11. **`events`** — two `agent`/`fixed` rows (the audit-feed narration), each `detail_json` carrying the diff.

Rerun with `retry_budget=1`: everything through step 8 repeats on job 94 (`parent_job_id=93`, `output_dir=/data/runs/94`), the first date-format attempt fails (`outcome=failed`, `consumed=1`), budget hits zero → `job_events` `interrupt`, `jobs.status=interrupted`, `error_summary` populated. The human edits the expression in the Interrupted panel → a `job_overrides` row with `source=user` → `Resume` re-enters at `current_step='validate'`.

### 3.17 What this adds to the v3 sketch

Four things beyond a straight expansion of v3 §3, each because §2/§4/§5 of *this* document already assume it:

- **`inbox_files`** — §4's `POST /schemas/input/draft-from-file {file_id}` and intake's dedupe both need a file registry; v3 had nowhere to put a `file_id`.
- **`job_overrides`** — §2.3's `Revert & edit` / `Rerun with my version` and §5's "only the deterministic backend can act" require run-scoped values. Without it, an autopilot fix silently mutates a committed schema, which breaks versioning and makes the autonomy pitch untrue. (Carried over from the v1/v2 designs.)
- **`default_settings`** — §2.1's global autonomy dial had no home.
- **`ai_interventions.outcome='proposed'` + `applied_by`** — §5's review-first mode writes proposals that wait for a human click. Folding this into `outcome` rather than adding a `proposals` table keeps one row per attempt, so the budget query stays a single `COUNT`.

Plus the columns the prose already relies on: `structure_fingerprint`, `filename_patterns_json`, and `file_format` (the matcher's three-factor match), `rows_kept` (the precondition count the timeline prints), `job_events.seq` (sub-second ordering), `mappings.waived` (the commit gate), and `error_class` (the third component of the issue key).

---

## 4. Backend — API + Services

### REST (prefix `/api`)

```
GET  /fs/list?path=…               server-side directory listing for §2.1's picker,
                                   bounded by INGEST_ROOTS
POST /inbox/add                    {path, recursive?} → registers one file, or every
                                   file in a folder, in place. Makes no copies
GET  /feed?filter=…                cards (paginated)
WS   /ws                           feed + job event stream

GET/POST/PATCH/DELETE /schemas/master, /schemas/input
POST /schemas/input/{id}/commit    assigns system_name + version
POST /schemas/input/draft-from-file    {file_id} → agent drafts full input schema
POST /schemas/master/draft-from-spec   {text|file_id} → agent drafts master
POST /mappings/check               {expression} → DuckDB syntax result + row-1 preview
POST /mappings/{id}/regenerate     optional {instruction} → new expression + confidence

POST /jobs                         {input_schema_id, input_path, output_dir?,
                                    run_at?, autonomy_mode?, retry_budget?}
GET  /jobs?status=…&schema=…       search
GET  /jobs/{id}                    header + config
GET  /jobs/{id}/events             timeline (also streamed on WS)
POST /jobs/{id}/pause|resume|rerun|run-now
PATCH /jobs/{id}/config            budget, schedule (state-gated)
POST /jobs/{id}/apply-fix          {target, new_value} → human fix, then resume
```

Audit is middleware: every mutating request and every agent action writes an `events` row. Login/logout write `events` too.

### Adding files

One entry point. `POST /inbox/add {path, recursive?}` stats the path and registers either that one file or every file in the folder, in place — no copies, and the originals are never touched again. It is an explicit user action: nothing is picked up unattended, and there is no filesystem watcher.

The path itself comes from `GET /fs/list`, which enumerates the server's own directories for §2.1's picker. That indirection is not decoration: a browser will not hand JavaScript a real filesystem path, so a drag-and-drop upload can only supply bytes — which on a single-box deployment means copying a file from the GB10 to itself. Having the server enumerate its own disk is what makes "no copies" achievable at all, and it is why `/fs/list` shares `/inbox/add`'s `INGEST_ROOTS` bound rather than browsing the whole machine.

Then, per file: fingerprint (extension, first-KB sniff of delimiter/width, header row, column count) → test against every committed schema's `filename_patterns_json` (any one may match), structural metadata, **and** `file_format` (all three must agree — this is your "confirm the file really matches" check) → exactly one match ⇒ create job per that schema's autonomy mode; zero or ambiguous matches ⇒ invoke draft agent ⇒ `schema_draft` card. One file, one job, always — a folder of 20 files is 20 independent jobs, so one bad file can't take the other 19 down with it.

`ux_inbox_hash` makes re-adding idempotent: point at the same folder next week and only the new files are ingested. A collision from a single-file add surfaces the duplicate card with **Run anyway**; from a folder add it is counted and skipped, and the response is `{created, skipped}`.

Three guardrails, all constants in `core/config.py`: `INGEST_ROOTS` bounds which paths `/inbox/add` will accept — without it the endpoint will read any file on the box — `SCAN_MAX_FILES` caps a single folder add so it can't flood the feed, and `JOB_CONCURRENCY` bounds how many `queued` jobs the worker pool runs at once, since a folder add can create far more jobs than the GB10 wants to run in parallel.

### ETL engine (per job, a plain state machine)

```
IMPORT → PRECONDITION → MAP (per master field) → VALIDATE (per field w/ regex)
       → EXPORT → FINISHED
any step error → AgentOrchestrator.handle(issue) → retry step | INTERRUPTED
```

Implementation: load input into a DuckDB table (`read_csv` with schema metadata, or a width-splitter for fixed); apply precondition as a filtered view; build one `SELECT <expr AS field, …>` from mappings; validate with `regexp_matches` per required field collecting offending rows; export parquet + a 100-row CSV sample for the UI.

### Agent bridge

The backend's interface to the agentic half is one function: `agent_bridge.run(task, context) → proposal_json`. It dispatches a task to the corresponding OpenClaw sub-agent (see §5), waits for the proposal file to land in `/data/proposals/`, validates it against a strict JSON schema, and returns it. Keeping this seam thin means the app never depends on OpenClaw internals — if anything about the (alpha) stack misbehaves on the day, the bridge can fall back to a direct call against the local Nemotron endpoint with the same prompt templates.

Three tasks cross the bridge:

**`triage`** — new unmatched file. Context: fingerprint + committed schema summaries. Proposal: `{match: schema_id | null, confidence}`. (Intake only invokes this when deterministic matching is ambiguous.)

**`draft_schema`** — Context: file head (~100 lines), fingerprint, list of committed master schemas (names + fields + descriptions). Proposal: strict JSON — metadata, fields, filename_patterns (a list, though a draft agent will usually propose one), chosen master, mappings with per-item confidence. The backend validates every expression through DuckDB before accepting; any that fail syntax get demoted to `confidence: low` with a `TODO` expression rather than silently broken SQL.

**`fix_issue`** — Context: issue key, error excerpt, current metadata/mapping, ≤5 offending output values, the raw input values behind them, sample rows. Proposal: `{target_type, target_id, new_value, rationale}`. The backend applies it (per autonomy policy), logs an `ai_interventions` row + `ai_fix` job event, and re-runs the failed step only.

**Budget manager (backend-side, deterministic):** `budgets: dict[issue_key, int]`, initialized to the job's retry budget on first sight of a key, decremented per failed fix, `INTERRUPTED` at zero. New key ⇒ new entry (the reset-on-new-issue rule). The agent never sees or manages its own budget — autonomy limits are enforced outside the sandbox, which is exactly the story OpenShell tells at the infrastructure layer.

Keep all prompts as versioned template files so you can tune them at the venue.

---

## 5. How the Three Stacks Are Used

They nest rather than compete: NemoClaw (deployment) runs OpenClaw (agents) inside OpenShell (sandbox), with Nemotron (model) served locally. One `nemoclaw onboard`-style setup stands up the entire agentic half. NemoClaw is alpha software — treat the exact commands and APIs below as to-be-verified on hackathon morning, and keep the agent bridge (§4) as your insulation layer.

### OpenClaw — the agent brain

The "always-on business agent" the hackathon asks for *is* an OpenClaw assistant whose job is data onboarding. Its three responsibilities are implemented as OpenClaw sub-agents:

| Sub-agent | Fires when | Produces |
|---|---|---|
| `triage` | intake can't deterministically match an added file | match-or-draft decision |
| `schema-draft` | triage says "no match" or user clicks New-from-sample | full input/master schema proposal JSON |
| `fix-it` | ETL step fails and autonomy policy allows | metadata/mapping patch proposal JSON |

The sub-agents get a small, backend-defined toolset — `read_file_head(path)`, `check_sql(expr)` (proxied to DuckDB `PREPARE`), `list_committed_schemas()`, `write_proposal(json)` — each a thin HTTP tool calling back into FastAPI. Because every tool call round-trips through the backend, every agent action lands in the `events` audit table automatically. The agent does not get raw DB access, shell access to outputs, or the ability to apply its own proposals.

### NemoClaw — deployment and inference

NemoClaw is how the agentic half exists on the machine at all: it bootstraps OpenClaw, creates the OpenShell sandbox, applies initial filesystem/network policy, and configures inference routing to a locally served Nemotron model on the GB10 GPU. Practically, this is your setup step in the first hour of the day, and Nemotron becomes the model behind both the sub-agents and any direct completions the bridge falls back to. Demo line for judges: "the entire AI plane was stood up with one command and never leaves the device."

### OpenShell — the governance layer (and your differentiator)

OpenShell's zero-permission, policy-enforced sandbox is not just compliance — it *is* the product story for an enterprise ETL agent that touches company data. Configure the policy so the sandbox has: read-only access to `/data/samples` — the only place file content is ever exposed to the agent, and the reason source files may live anywhere on the box; write access only to `/data/proposals`; no access to `app.db`, `/data/runs`, or the network. The agent can look at data and suggest; only the deterministic backend can act.

This maps one-to-one onto the autonomy dial from §2.4: **Manual** = bridge disabled entirely; **Review-first** = proposals are written but require a human click to apply; **Autopilot·N** = the backend auto-applies proposals up to N per issue key. The pitch: autonomy isn't a prompt instruction the model might ignore — it's enforced at the infrastructure layer, budget accounting outside the sandbox, file access by policy inside it.

### Requirement check

Using NemoClaw as the deployment layer means all three stacks are in play with distinct roles: OpenClaw (agent framework), NemoClaw (safe deployment + local inference), OpenShell (sandboxed execution + policy). If NemoClaw's alpha state bites on the day, the fallback pair is OpenClaw + OpenShell installed manually, with the bridge pointed at whatever local endpoint serves Nemotron — still satisfying 2-of-3.

---

## 6. Build Order for the Day

Sequenced so you always have a demoable slice:

1. **Hours 0–2 · Spine + stack bring-up (parallel).** One person: FastAPI + SQLite schema + DuckDB happy-path ETL as a function; hardcoded schema; CLI-triggered. Another: NemoClaw onboarding — sandbox up, Nemotron serving, one OpenClaw sub-agent answering a hello-world task through the bridge. *(Demoable: file → parquet, and a live local agent.)*
2. **Hours 2–4 · Inbox.** Intake (`/fs/list` + `/inbox/add`), feed, WebSocket, file picker, running/done cards. *(Demoable: pick a file → watch it run.)*
3. **Hours 4–6 · Fix-it loop.** Error capture, `fix_issue` over the bridge, proposal apply, diff events, budget manager, interrupted state + resume endpoint. *(Demoable: broken file heals itself inside a sandbox — the money shot.)*
4. **Hours 6–8 · Schema Studio + draft agent.** Two-panel review, confidence badges, syntax check, commit/versioning, `draft_schema` wired. *(Demoable: unknown vendor → reviewed → committed → auto-runs.)*
5. **Remaining · Polish.** Job timeline detail view, autonomy dial, master-schema drafting, ⌘K bar, stat chips — in that order; cut from the bottom.

**Pre-stage three demo files:** (1) known vendor, clean → autopilot end-to-end; (2) unknown vendor → draft-review flow; (3) known vendor, sabotaged (wrong delimiter + bad date format) → two self-corrections on the timeline; run it again with budget 1 → interruption → human fix → resume. That's the full narrative in ~5 minutes.

**Deliberate cuts:** real auth (fake user chip), multi-file joins, pause mid-step (pause = stop between steps), fixed-width drag-guides (static rendering only), non-SQL validation types.
