# Self-Healing Universal ETL — Design Document
**Dell x NVIDIA GB10 Hackathon · Local-first, fully on-device**

---

## 1. One-line pitch

A universal ETL platform where business users define schemas and SQL-expression mappings through a web UI, and when a job breaks — bad import metadata, failed validations, broken mapping logic — an autonomous agent (OpenClaw, sandboxed in NVIDIA OpenShell, powered by local Nemotron inference via NemoClaw) diagnoses and repairs it, up to a user-configured retry budget, with every intervention audited and reviewable.

The "always-on business agent" framing for judges: the agent isn't a chatbot bolted on — it's an on-call data engineer that lives inside the pipeline.

---

## 2. System Architecture

Everything runs on the Dell Pro Max with GB10. No cloud calls.

```
┌─────────────────────── Dell Pro Max (GB10) ───────────────────────┐
│                                                                    │
│  Browser (localhost:5173)                                          │
│      │  HTTP + SSE                                                 │
│      ▼                                                             │
│  ┌──────────────────────── Backend (FastAPI) ───────────────────┐ │
│  │  REST API │ Auth/Audit │ Job Orchestrator │ AI Service        │ │
│  └──────┬──────────┬───────────────┬──────────────┬─────────────┘ │
│         │          │               │              │               │
│         ▼          ▼               ▼              ▼               │
│   SQLite       DuckDB         Filesystem     NemoClaw stack       │
│   (app         (ETL engine:   (input dirs,   ┌─────────────────┐ │
│    metadata:    import, map,   output dirs,  │ Managed          │ │
│    users,       validate,      job work      │ inference        │ │
│    schemas,     export)        dirs)         │ (Nemotron, local)│ │
│    jobs,                                     ├─────────────────┤ │
│    audit)                                    │ OpenShell        │ │
│                                              │ sandbox          │ │
│                                              │  └─ OpenClaw     │ │
│                                              │     repair agent │ │
│                                              └─────────────────┘ │
└────────────────────────────────────────────────────────────────────┘
```

Two databases on purpose:

- **SQLite** — application metadata (users, schemas, jobs, audit log). Simple, zero-ops, transactional. Perfect for a one-day build.
- **DuckDB** — the ETL *execution* engine. This is the key technical decision: your mapping logic is literally SQL expressions (`CONCAT(INITCAP(f_name), ' ', INITCAP(l_name))`), your preconditions are SQL `WHERE` clauses, and your validations are regexes. DuckDB natively reads CSV and Parquet, handles delimiters, skip-rows, and fixed-width (via substring slicing on a raw-line read), executes those expressions at columnar speed, and validates with `regexp_matches()`. You don't build an expression engine — you *are* one. Syntax checking in the mapping UI is a DuckDB `PREPARE`/`EXPLAIN` dry-run against a one-row sample.

---

## 3. How the required stacks are used

You need 2 of 3; this design uses all three naturally, because NemoClaw is the installer/manager for the other two.

**NemoClaw** is the deployment and inference layer. One command sets up the agent stack and serves Nemotron locally on the GB10 through managed inference. The backend's AI Service calls this local endpoint for the "inline assist" features: inferring file metadata and field lists from an uploaded sample, drafting mapping expressions, and generating field descriptions and validation regexes for master schemas. These are plain request/response LLM calls — fast, synchronous, no agent needed.

**OpenShell** is the sandbox runtime for the *repair agent*. When a job fails and has AI budget remaining, the orchestrator spawns a repair task inside an OpenShell sandbox with a filesystem policy scoped to exactly: the job's working directory (read/write), a small sample of the offending input file (read-only), the error log, and the job-scoped schema copy. Default-deny networking means the agent physically cannot exfiltrate business data — a genuinely strong demo point on a "local-first AI" hackathon. Bonus: OpenShell's action audit trail is real data you can surface in the job-detail "AI intervention history" panel instead of building your own agent telemetry.

**OpenClaw** is the repair agent itself. It receives a structured task ("import failed with this error; here are the file head, the metadata, the mapping expression"), investigates inside the sandbox, and returns a structured patch (JSON: new metadata values, or a corrected mapping expression). The backend — not the agent — applies the patch and re-runs the failed stage. Keeping apply-and-rerun on the backend side keeps the agent's blast radius at zero and makes every fix reviewable before and after.

---

## 4. Database Design (SQLite)

```sql
-- ============ Identity & Audit ============
CREATE TABLE users (
  id             INTEGER PRIMARY KEY,
  email          TEXT UNIQUE NOT NULL,
  company_domain TEXT NOT NULL,          -- derived from email; gates data access
  display_name   TEXT,
  created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE sessions (
  id          INTEGER PRIMARY KEY,
  user_id     INTEGER NOT NULL REFERENCES users(id),
  login_at    TIMESTAMP NOT NULL,
  logout_at   TIMESTAMP                  -- null while active
);

CREATE TABLE audit_log (
  id          INTEGER PRIMARY KEY,
  user_id     INTEGER REFERENCES users(id),   -- null for system/agent actions
  actor       TEXT NOT NULL,             -- 'user' | 'system' | 'ai_agent'
  action      TEXT NOT NULL,             -- 'schema.create','schema.edit','schema.delete',
                                         -- 'schema.commit','job.run','job.pause','job.resume',
                                         -- 'job.interrupt.resolve','auth.login','auth.logout',...
  entity_type TEXT,                      -- 'master_schema' | 'input_schema' | 'job'
  entity_id   INTEGER,
  detail      TEXT,                      -- JSON blob (diff, params)
  created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ============ Master (destination) schemas ============
CREATE TABLE master_schemas (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL,
  version     INTEGER NOT NULL DEFAULT 1,
  status      TEXT NOT NULL DEFAULT 'draft',   -- 'draft' | 'committed'
  created_by  INTEGER REFERENCES users(id),
  created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(name, version)
);

CREATE TABLE master_fields (
  id               INTEGER PRIMARY KEY,
  master_schema_id INTEGER NOT NULL REFERENCES master_schemas(id),
  position         INTEGER NOT NULL,
  name             TEXT NOT NULL,
  description      TEXT,
  validation_regex TEXT,                 -- optional
  is_required      BOOLEAN NOT NULL DEFAULT 0
);

-- ============ Input (source) schemas ============
CREATE TABLE input_schemas (
  id               INTEGER PRIMARY KEY,
  system_name      TEXT UNIQUE,          -- '<vendor>_<master>_<ncols|width>_v<N>' — generated on commit
  vendor_name      TEXT NOT NULL,
  master_schema_id INTEGER NOT NULL REFERENCES master_schemas(id),
  version          INTEGER NOT NULL DEFAULT 1,
  status           TEXT NOT NULL DEFAULT 'draft',  -- 'draft' | 'committed'
  file_format      TEXT NOT NULL,        -- 'csv' | 'parquet' | 'fixed_width'
  delimiter        TEXT,                 -- csv only
  skip_rows        INTEGER DEFAULT 0,
  row_width        INTEGER,              -- fixed_width only
  precondition_sql TEXT,                 -- WHERE-clause filter over source fields
  wizard_step      INTEGER DEFAULT 1,    -- resume-in-progress for uncommitted drafts
  created_by       INTEGER REFERENCES users(id),
  created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE input_fields (
  id              INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id),
  position        INTEGER NOT NULL,
  name            TEXT NOT NULL,
  width           INTEGER               -- fixed_width only
);

CREATE TABLE field_mappings (
  id              INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id),
  master_field_id INTEGER NOT NULL REFERENCES master_fields(id),
  expression_sql  TEXT,                  -- DuckDB SQL expression
  UNIQUE(input_schema_id, master_field_id)
);

-- ============ ETL jobs ============
CREATE TABLE etl_jobs (
  id               INTEGER PRIMARY KEY,
  input_schema_id  INTEGER NOT NULL REFERENCES input_schemas(id),
  parent_job_id    INTEGER REFERENCES etl_jobs(id),  -- set on rerun; never overwrite output
  input_dir        TEXT NOT NULL,
  output_dir       TEXT NOT NULL,        -- system appends /run_<jobid> to guarantee fresh dir
  status           TEXT NOT NULL,        -- 'scheduled'|'queued'|'running'|'paused'
                                         -- |'interrupted'|'finished'|'failed'|'cancelled'
  current_stage    TEXT,                 -- 'import'|'precondition'|'map:<field>'|'validate:<field>'|'export'
  ai_retry_limit   INTEGER NOT NULL DEFAULT 1,   -- per-issue budget; editable while paused/interrupted
  scheduled_at     TIMESTAMP,
  started_at       TIMESTAMP,
  paused_at        TIMESTAMP,
  finished_at      TIMESTAMP,
  created_by       INTEGER REFERENCES users(id)
);

CREATE TABLE job_issues (
  id          INTEGER PRIMARY KEY,
  job_id      INTEGER NOT NULL REFERENCES etl_jobs(id),
  issue_key   TEXT NOT NULL,             -- e.g. 'import' or 'validate:full_name' — the reset unit
  stage       TEXT NOT NULL,
  error_log   TEXT,
  sample_rows TEXT,                      -- JSON: offending source values + faulty outputs
  status      TEXT NOT NULL,             -- 'open' | 'ai_fixed' | 'user_fixed' | 'exhausted'
  created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE ai_interventions (
  id          INTEGER PRIMARY KEY,
  issue_id    INTEGER NOT NULL REFERENCES job_issues(id),
  attempt_no  INTEGER NOT NULL,          -- counts against ai_retry_limit for THIS issue only
  agent_input TEXT,                      -- JSON: what context the agent was given
  patch       TEXT,                      -- JSON: what it changed (metadata diff / new expression)
  outcome     TEXT NOT NULL,             -- 'success' | 'failed'
  created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Job-scoped schema overrides: AI/user fixes during a run never mutate the committed schema
CREATE TABLE job_schema_overrides (
  id          INTEGER PRIMARY KEY,
  job_id      INTEGER NOT NULL REFERENCES etl_jobs(id),
  target      TEXT NOT NULL,             -- 'metadata' | 'mapping:<master_field>'
  value       TEXT NOT NULL,             -- JSON
  source      TEXT NOT NULL              -- 'ai' | 'user'
);
```

Design notes worth defending to judges: `job_issues.issue_key` is the unit your retry-counter resets on — a new issue key gets a fresh budget, and only repeated attempts on the *same* key burn it down, exactly as you specified. `job_schema_overrides` means a mid-run AI fix is scoped to that job; the user can later promote a good fix back into the committed schema (that promotion is an audited `schema.edit`). Reruns get a new row with `parent_job_id` and a fresh `run_<id>` output subdirectory, so nothing is ever overwritten.

System-name generation on commit: look up existing `input_schemas` with the same `(vendor_name, master_schema, ncols-or-width)`; if found, `version = max + 1`, else `v1`.

---

## 5. Backend Design (FastAPI + worker)

### 5.1 API surface

| Area | Endpoints |
|---|---|
| Auth | `POST /auth/register`, `POST /auth/login`, `POST /auth/logout` |
| Dashboard | `GET /stats/schemas`, `GET /stats/jobs` (pie-chart aggregates) |
| Master schemas | `GET /master-schemas?name=&status=`, `POST /master-schemas`, `PUT /master-schemas/{id}`, `POST /master-schemas/{id}/commit`, `DELETE .../{id}` |
| Input schemas | `GET /input-schemas?vendor=&name=&master=&n_fields=`, `POST /input-schemas` (creates draft), `PUT .../{id}` (autosave any wizard step), `POST .../{id}/commit`, `DELETE .../{id}` |
| Expression check | `POST /expressions/validate` → DuckDB dry-run, returns ok/error+position |
| AI assist | `POST /ai/infer-schema` (sample file upload → metadata + field list + draft mappings), `POST /ai/suggest-mapping`, `POST /ai/master-field-help` (description + regex) |
| Jobs | `POST /jobs` (run now or scheduled), `GET /jobs?status=&schema=`, `GET /jobs/{id}`, `POST /jobs/{id}/pause\|resume\|cancel\|rerun`, `PATCH /jobs/{id}` (edit ai_retry_limit, schedule), `GET /jobs/{id}/events` (SSE live stream) |

Every mutating endpoint writes an `audit_log` row in the same transaction. Auth can be dead simple for the demo (signed session cookie); the *audit trail* is the feature, not the login.

### 5.2 Job orchestrator

A single background worker (asyncio task or a thread; APScheduler for scheduled jobs) pulls queued jobs and drives a stage pipeline. Each stage is a pure function over the job's DuckDB working database:

```
IMPORT  →  PRECONDITION  →  for each master field: MAP → VALIDATE  →  EXPORT
```

**IMPORT** builds a `source` table: `read_csv(path, delim=?, skip=?)` or `read_parquet(...)`; fixed-width reads raw lines then slices by the widths in `input_fields`. **PRECONDITION** creates a filtered view using `precondition_sql`. **MAP** runs `SELECT <expression_sql> AS <field> FROM filtered` per master field (or one big SELECT; per-field keeps error attribution clean, which your AI loop needs). **VALIDATE** counts `regexp_matches(value, regex) = false` rows and, for required fields, nulls. **EXPORT** writes Parquet + CSV into the job's `run_<id>` output dir.

Pause is checked between stages (and between fields) via a status flag; state persists in `etl_jobs.current_stage`, so resume just continues from the recorded stage. Progress events stream to the UI over SSE.

### 5.3 The self-healing loop (the demo centerpiece)

```
stage fails
  └─ create/lookup job_issue(issue_key)
       attempts = count(ai_interventions for this issue)
       ├─ attempts < ai_retry_limit AND limit > 0:
       │    1. assemble context: error log, file head (N rows),
       │       current metadata / mapping expression,
       │       offending source values + faulty outputs (for validation issues)
       │    2. spawn OpenClaw task in OpenShell sandbox
       │       (fs policy: job workdir rw, sample ro; network: deny)
       │    3. agent returns JSON patch
       │    4. backend records ai_intervention, writes job_schema_override,
       │       re-runs the failed stage
       │    5. success → issue.status='ai_fixed', continue pipeline
       │       failure → loop (attempts now +1)
       └─ budget exhausted (or limit = 0 = "No AI"):
            issue.status='exhausted', job.status='interrupted' (resumable)
            → user reviews issue + full AI attempt history in the UI,
              edits metadata/mapping, hits Resume
```

Counter semantics exactly as you specified: the budget is per `issue_key`, so import-fix then a later validation failure on `full_name` then another on `dob` are three fresh budgets; only re-attempts on the same key consume it.

For a one-day build, have a fallback mode where the "agent" is a single structured Nemotron call (context in, JSON patch out) and the OpenShell-sandboxed OpenClaw path is the showcase mode — same interface, so you can demo whichever is stable by 4pm.

---

## 6. Frontend Design (React + Vite, localhost)

### 6.1 Route map

| Route | Section | Purpose |
|---|---|---|
| `/login`, `/register` | S-1 | Email auth; company-domain detection shown at register |
| `/` | S0 | Dashboard: two donut charts (schema completion: committed / draft-in-progress; jobs: running / scheduled / paused / interrupted / finished / failed) + recent-activity feed from `audit_log` |
| `/schemas` | S1 | Search form (any-field-optional: name, vendor, master, #fields, status) → results table with **View / Edit / Delete** per row |
| `/schemas/master/new`, `/schemas/master/:id` | S2-master | Single page: schema name + field rows (name, description, regex, required) with per-field **AI assist** buttons; Save Draft / Commit |
| `/schemas/input/new`, `/schemas/input/:id` | S2-input | 4-step wizard (below); View mode = same wizard, read-only |
| `/jobs/new` | S3 | Run ETL form |
| `/jobs` | S4 | Job search (schema, status, date) → results table, status badges |
| `/jobs/:id` | S5 | Status-adaptive job detail |

### 6.2 Input-schema wizard (the flow that needed the most tightening)

A left-rail stepper with autosave on every step (this is what powers "uncommitted schema resumes exactly where you left off" — persist `wizard_step`).

**Step 0 — optional AI kickstart.** Drop a sample file. Backend calls `/ai/infer-schema`; the wizard pre-fills every later step, each AI-filled control marked with a subtle "AI-suggested" chip so review-and-edit is natural. This one interaction is your best demo moment for the assist side.

**Step 1 — File metadata.** Format (csv / parquet / fixed-width), delimiter or row width, skip-rows, and target master schema via an inline typeahead searching *committed* masters only.

**Step 2 — Source fields.** Editable grid: name (+ width column when fixed-width). Paste-from-clipboard bulk entry saves demo time.

**Step 3 — Precondition.** SQL WHERE editor with live syntax check (`/expressions/validate`) and a "preview matching rows" button against the sample file if one was uploaded.

**Step 4 — Field mapping.** Two-column layout: left, every master field (required ones flagged); right, an expression editor per field with (a) live syntax check on blur, (b) live *preview value* computed from sample row 1 when a sample exists, (c) a collapsible function palette (CONCAT, SPLIT, REPLACE, INITCAP, TRY_CAST, …) that inserts snippets, and (d) per-field "AI suggest" button. Footer: **Save Draft** always; **Commit** disabled until all required master fields have syntactically valid expressions (missing-required shows the warning you described). Commit reveals the generated `system_name` and version.

### 6.3 Run-ETL page (S3)

Committed-input-schema picker, input dir, output base dir, Run Now vs Schedule (datetime), and the AI budget as a labeled stepper: **0 = No AI (interrupt on first issue) · 1 · 2 · 3 attempts per issue**, with one line of copy explaining that the budget resets for each new issue.

### 6.4 Job detail (S5) — one page, four states

A shared header (schema, dirs, timestamps, live stage progress bar via SSE) plus a status-dependent body. **Finished:** duration, output dir, sample of transformed data (first 50 rows in a table), and an **AI Interventions** timeline — issue → context → patch diff (old expression vs new, rendered as a diff) → outcome; each intervention has "revert & edit," and a **Rerun** button that spawns a child job into a fresh directory. **Paused:** everything above plus elapsed/paused-at, current stage + remaining stages checklist, editable `ai_retry_limit`, Resume / Reschedule / Restart. **Scheduled:** scheduled time, Run Now override, editable config. **Interrupted:** the blocking issue front and center — error log, offending sample values, full AI attempt history for that issue — an inline editor to fix the metadata or mapping (job-scoped override, with an "also update committed schema" checkbox), then Resume / Restart.

---

## 7. Day-of build order (suggested)

Morning: DuckDB pipeline as a pure Python module (import→map→validate→export, hardcoded schema) — get one file transforming end-to-end first, everything else is UI around it. Then SQLite models + FastAPI CRUD + the wizard happy path. Early afternoon: job orchestrator + SSE + the Nemotron-call repair fallback. Late afternoon: OpenShell/OpenClaw sandboxed repair path + the interventions timeline + dashboard charts. Auth last — a cookie and the audit table are enough.

Demo script: upload a messy vendor CSV → AI infers the whole schema → commit → run with budget 2 → watch it fail on a validation, watch the sandboxed agent patch the mapping live in the timeline → finished job, diff on screen, all local.
