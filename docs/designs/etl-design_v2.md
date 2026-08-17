# DropETL — An Always-On Data Engineer, Running Locally
**Dell x NVIDIA GB10 Hackathon · Design Document v2**

---

## 1. What it is

You don't run ETL. You drop a file.

DropETL is an always-on agent that watches a folder. When a vendor file lands, it identifies which schema the file belongs to, transforms it into the company's master format, validates every field, heals its own failures, and delivers the output — all locally on the Dell Pro Max with GB10, with zero cloud calls. Humans define schemas, review exceptions, and approve the agent's proposals; every human decision teaches the system to handle more on its own next time.

The web UI is the **supervision surface**, not the workflow. The agent is the product.

---

## 2. Core loop

```
file lands in drop folder
   │
   ▼
[1] Completeness check ─ size stable for N sec (skip half-written files)
[2] Dedupe ─ content hash seen before? → log duplicate, stop
[3] Resolve ─ which input schema is this?
      Tier 1  routing rule   (subfolder / filename pattern)     → confident
      Tier 2  fingerprint    (delimiter + header set / width)   → confident
      Tier 3  agent classify (Nemotron: file head vs schemas)   → ranked guess
      Tier 4  escalate       → Inbox triage, human decides
   │
   ▼
[4] Autonomy policy ─ per rule: full-auto │ hold-output │ notify-only
   │
   ▼
[5] Run job ─ IMPORT → FILTER → MAP → VALIDATE → EXPORT  (DuckDB)
      on failure: self-healing loop (§6), budget per issue
   │
   ▼
[6] Deliver output (fresh run dir) ─ or interrupt for human review
      every action → audit log → live activity feed
```

Trust escalation: a Tier-3 match or a new schema always gets one human confirmation; confirming mints a routing rule, so that vendor is Tier-1 (instant, no LLM) forever after. The system gets *more deterministic over time*.

---

## 3. System architecture

Everything on-device.

```
┌────────────────────── Dell Pro Max (GB10) ──────────────────────┐
│                                                                  │
│  Drop folder(s)          Browser (localhost:5173, React)         │
│      │                        │ HTTP + SSE                       │
│      ▼                        ▼                                  │
│  ┌────────────────── Backend (FastAPI) ─────────────────────┐   │
│  │ Watcher │ Resolver │ Job Orchestrator │ AI Service │ API │   │
│  └───┬─────────┬─────────────┬────────────────┬─────────────┘   │
│      ▼         ▼             ▼                ▼                  │
│   SQLite    DuckDB       Filesystem      NemoClaw stack          │
│   (metadata: (ETL engine) (drop, work,   ├ Managed inference     │
│    schemas,               output dirs)   │  (Nemotron, local)    │
│    jobs, rules,                          ├ OpenShell sandbox     │
│    audit)                                │  └ OpenClaw agent     │
└──────────────────────────────────────────────────────────────────┘
```

**Two databases, on purpose.** SQLite holds app metadata (schemas, jobs, rules, audit) — zero-ops, transactional. DuckDB *executes* the ETL: it natively reads CSV/Parquet, handles skip-rows and delimiters, slices fixed-width lines, runs your mapping expressions (`CONCAT(INITCAP(f_name), ' ', INITCAP(l_name))`) at columnar speed, validates with `regexp_matches()`, and syntax-checks expressions via `PREPARE` dry-runs. The mapping language users write **is** DuckDB SQL — no custom expression engine to build.

---

## 4. Stack usage (OpenClaw · NemoClaw · OpenShell)

**NemoClaw** — deployment + inference layer. One command installs the agent stack and serves Nemotron locally. The backend calls this endpoint for all fast, synchronous AI: file classification (Tier 3), schema inference from a dropped file, mapping-expression suggestions, description/regex generation.

**OpenShell** — sandbox for the repair agent. Repair tasks run inside an OpenShell sandbox with filesystem policy scoped to exactly the job's work dir (rw) and a file sample (ro), network denied. The agent that touches business data physically cannot phone home — the local-first pitch, enforced by policy. OpenShell's own audit trail feeds the "AI intervention history" panel.

**OpenClaw** — the repair agent. Receives a structured task (error log, file head, current metadata/expression), investigates in the sandbox, returns a **JSON patch**. The backend — never the agent — applies the patch and re-runs the stage. Zero blast radius, every fix reviewable.

Fallback for demo safety: a "lite" repair mode that is a single structured Nemotron call returning the same JSON patch. Identical interface — demo whichever is stable.

---

## 5. Database design (SQLite)

```sql
-- ===== Identity & audit =====
CREATE TABLE users (
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL,
  company_domain TEXT NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY,
  actor TEXT NOT NULL,            -- 'user' | 'system' | 'ai_agent'
  user_id INTEGER REFERENCES users(id),   -- null for system/agent
  action TEXT NOT NULL,           -- 'file.received','file.resolved','schema.commit',
                                  -- 'job.run','job.interrupt','rule.created',...
  entity_type TEXT, entity_id INTEGER,
  detail TEXT,                    -- JSON
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

-- ===== Schemas =====
CREATE TABLE master_schemas (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'draft',        -- 'draft' | 'committed'
  created_by INTEGER REFERENCES users(id),
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(name, version));

CREATE TABLE master_fields (
  id INTEGER PRIMARY KEY,
  master_schema_id INTEGER NOT NULL REFERENCES master_schemas(id),
  position INTEGER NOT NULL, name TEXT NOT NULL,
  description TEXT, validation_regex TEXT,
  is_required BOOLEAN NOT NULL DEFAULT 0);

CREATE TABLE input_schemas (
  id INTEGER PRIMARY KEY,
  system_name TEXT UNIQUE,        -- '<vendor>_<master>_<ncols|width>_v<N>', generated on commit
  vendor_name TEXT NOT NULL,
  master_schema_id INTEGER NOT NULL REFERENCES master_schemas(id),
  version INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'draft',
  file_format TEXT NOT NULL,      -- 'csv' | 'parquet' | 'fixed_width'
  delimiter TEXT, skip_rows INTEGER DEFAULT 0, row_width INTEGER,
  precondition_sql TEXT,          -- WHERE-clause row filter
  header_fingerprint TEXT,        -- normalized header set / width — Tier-2 match key
  wizard_step INTEGER DEFAULT 1,  -- resume point for drafts
  created_by INTEGER REFERENCES users(id),
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE input_fields (
  id INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id),
  position INTEGER NOT NULL, name TEXT NOT NULL,
  width INTEGER);                 -- fixed_width only

CREATE TABLE field_mappings (
  id INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id),
  master_field_id INTEGER NOT NULL REFERENCES master_fields(id),
  expression_sql TEXT,            -- DuckDB SQL expression
  UNIQUE(input_schema_id, master_field_id));

-- ===== Routing & inbox =====
CREATE TABLE routing_rules (
  id INTEGER PRIMARY KEY,
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id),
  subfolder TEXT,                 -- e.g. 'inbox/acme/'
  filename_pattern TEXT,          -- glob, e.g. 'ACME_CLAIMS_*.csv'
  autonomy TEXT NOT NULL DEFAULT 'hold_output',  -- 'full_auto'|'hold_output'|'notify_only'
  created_from TEXT,              -- 'manual' | 'confirmation'  (trust-escalation trail)
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE inbox_files (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL, content_hash TEXT UNIQUE,
  resolved_by TEXT,               -- 'rule' | 'fingerprint' | 'agent' | 'human' | null
  input_schema_id INTEGER REFERENCES input_schemas(id),
  agent_candidates TEXT,          -- JSON: ranked matches + confidence + reasoning (Tier 3)
  status TEXT NOT NULL,           -- 'received'|'resolved'|'needs_review'|'duplicate'|'rejected'
  received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

-- ===== Jobs & self-healing =====
CREATE TABLE etl_jobs (
  id INTEGER PRIMARY KEY,
  inbox_file_id INTEGER REFERENCES inbox_files(id),   -- null for manual runs
  input_schema_id INTEGER NOT NULL REFERENCES input_schemas(id),
  parent_job_id INTEGER REFERENCES etl_jobs(id),      -- reruns; output never overwritten
  input_path TEXT NOT NULL,
  output_dir TEXT NOT NULL,       -- system appends /run_<jobid>
  status TEXT NOT NULL,           -- 'scheduled'|'queued'|'running'|'held'      (output staged)
                                  -- |'paused'|'interrupted'|'finished'|'failed'
  current_stage TEXT,             -- 'import'|'filter'|'map:<field>'|'validate:<field>'|'export'
  ai_retry_limit INTEGER NOT NULL DEFAULT 1,          -- per-issue budget; 0 = No AI
  scheduled_at TIMESTAMP, started_at TIMESTAMP, finished_at TIMESTAMP,
  created_by INTEGER REFERENCES users(id));

CREATE TABLE job_issues (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES etl_jobs(id),
  issue_key TEXT NOT NULL,        -- 'import' | 'validate:full_name' — the budget-reset unit
  stage TEXT NOT NULL, error_log TEXT,
  sample_rows TEXT,               -- JSON: offending source values + faulty outputs
  status TEXT NOT NULL,           -- 'open'|'ai_fixed'|'user_fixed'|'exhausted'
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE ai_interventions (
  id INTEGER PRIMARY KEY,
  issue_id INTEGER NOT NULL REFERENCES job_issues(id),
  attempt_no INTEGER NOT NULL,    -- counts against ai_retry_limit for THIS issue only
  agent_input TEXT,               -- JSON: context given to agent
  patch TEXT,                     -- JSON: metadata diff / new expression
  outcome TEXT NOT NULL,          -- 'success' | 'failed'
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);

CREATE TABLE job_schema_overrides (
  id INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES etl_jobs(id),
  target TEXT NOT NULL,           -- 'metadata' | 'mapping:<master_field>'
  value TEXT NOT NULL,            -- JSON
  source TEXT NOT NULL);          -- 'ai' | 'user'
```

Key invariants: mid-run fixes go to `job_schema_overrides` — committed schemas are never mutated by a run; a good fix can be *promoted* to the schema later (audited edit, bumps version). `issue_key` is the retry-budget unit — new issue, fresh budget; only re-attempts on the same key burn it. Reruns are child jobs with fresh `run_<id>` dirs. Duplicate files are caught by `content_hash`.

---

## 6. Backend design

### 6.1 Components

**Watcher** — polls drop folders every few seconds; picks up files whose size has been stable ≥3s; hashes, dedupes, inserts `inbox_files`, hands off to Resolver. (~100 lines.)

**Resolver** — walks the ladder: match `routing_rules` (subfolder + glob) → compute fingerprint, exact-match `header_fingerprint` on committed schemas → call AI Service to classify against a compact summary of all committed schemas → else mark `needs_review`. Confident resolutions create a job immediately, respecting the matched rule's autonomy level (Tier-2/3 first-time matches default to `hold_output`).

**Job Orchestrator** — single async worker + APScheduler for scheduled jobs. Drives the stage pipeline over a job-scoped DuckDB database:

```
IMPORT → FILTER(precondition) → per master field: MAP → VALIDATE → EXPORT
```

Per-field MAP/VALIDATE keeps error attribution clean (the healing loop needs to know *which* field broke). Pause/resume checks a status flag between stages; `current_stage` persists so resume continues in place. Progress streams to the UI via SSE.

**AI Service** — two modes, one interface:
*Assist* (sync Nemotron calls): classify file, infer schema from sample, suggest mapping, draft description/regex.
*Repair* (agentic): spawn OpenClaw in OpenShell sandbox → JSON patch back.

### 6.2 Self-healing loop

```
stage fails → create/find job_issue(issue_key)
  attempts = count(interventions for issue)
  if attempts < ai_retry_limit and limit > 0:
      context = error log + file head + current metadata/expression
                + offending values (validation issues)
      patch  = repair agent (OpenShell-sandboxed OpenClaw; lite = Nemotron call)
      record intervention → write job_schema_override → re-run stage
      success → issue 'ai_fixed', pipeline continues
      failure → loop (attempt +1)
  else:
      issue 'exhausted' → job 'interrupted' (resumable)
      human reviews issue + full AI attempt history, edits, resumes
```

### 6.3 API surface

| Area | Endpoints |
|---|---|
| Inbox | `GET /inbox?status=`, `POST /inbox/{id}/assign` (schema or "create new"), `POST /inbox/upload` (UI upload → writes into drop folder — same path) |
| Rules | `GET/POST/PATCH /rules` (pattern, autonomy level) |
| Master schemas | `GET /master-schemas`, `POST`, `PUT /{id}`, `POST /{id}/commit`, `DELETE /{id}` |
| Input schemas | `GET /input-schemas?vendor=&name=&master=&n_fields=`, `POST` (draft), `PUT /{id}` (autosave), `POST /{id}/commit`, `DELETE /{id}` |
| Expressions | `POST /expressions/validate` (DuckDB dry-run → ok / error+position) |
| AI assist | `POST /ai/infer-schema`, `POST /ai/suggest-mapping`, `POST /ai/master-field-help` |
| Jobs | `POST /jobs` (manual/scheduled), `GET /jobs?status=&schema=`, `GET /jobs/{id}`, `POST /jobs/{id}/pause|resume|cancel|rerun|release` (release = ship held output), `PATCH /jobs/{id}` (retry limit, schedule), `GET /jobs/{id}/events` (SSE) |
| Stats | `GET /stats/schemas`, `GET /stats/jobs`, `GET /activity` (audit feed) |

Every mutation writes `audit_log` in the same transaction. Auth: signed session cookie, company domain from email — the audit trail is the feature, login stays minimal.

---

## 7. Frontend design (React + Vite, localhost)

| Route | Page | Purpose |
|---|---|---|
| `/` | **Command Center** | Live activity feed (SSE) — "what the agent did"; donut charts (job statuses, schema completion); needs-attention strip: interrupted jobs, held outputs, files awaiting ID |
| `/inbox` | **Inbox / Triage** | Arrived files: how each resolved (rule/fingerprint/agent/human). For `needs_review`: file preview, agent's ranked candidates + reasoning, buttons **Use this schema** / **Create new from file**. Confirming offers "create routing rule" (with autonomy picker) |
| `/schemas` | Schema search | Optional-field search (name, vendor, master, #fields, status) → results with View / Edit / Delete |
| `/schemas/master/:id·new` | Master editor | Name + field rows (name, description, regex, required), per-field AI assist; Save Draft / Commit |
| `/schemas/input/:id·new` | Input wizard | 4 steps, autosave each (drafts resume at `wizard_step`) |
| `/jobs` | Job search | Filter by schema, status, date; status badges |
| `/jobs/:id` | Job detail | Status-adaptive (below) |
| `/jobs/new` | Manual run | Power-user path: schema, input path, output dir, run-now/schedule, AI budget stepper (0 = No AI · 1 · 2 · 3, "budget resets per issue") |

**Input-schema wizard.** Step 0 (optional): sample file → `/ai/infer-schema` pre-fills everything, AI-filled controls chipped "AI-suggested." When entered from Inbox "Create new from file," the dropped file *is* the sample — the whole wizard arrives pre-filled. Step 1: format, delimiter/width, skip-rows, target master (typeahead over committed masters only). Step 2: source-fields grid (+width for fixed-width; paste-bulk-entry). Step 3: precondition WHERE editor, live syntax check, preview-matching-rows. Step 4: mapping — master fields left (required flagged), per-field expression editor right with syntax-check on blur, live preview value from sample row 1, collapsible function palette (CONCAT, SPLIT, REPLACE, INITCAP, TRY_CAST…), per-field AI-suggest. Commit disabled until all required fields have valid expressions (warning lists the gaps); commit reveals generated `system_name` + version.

**Job detail.** Shared header: schema, paths, timestamps, live stage progress. Body by status —
*Finished*: duration, output dir, first-50-rows preview, **AI Interventions timeline** (issue → context → patch as an old-vs-new diff → outcome), per-fix "revert & edit," "promote fix to schema," Rerun (child job, fresh dir).
*Held*: same + validation summary and **Release output**.
*Paused*: elapsed, current stage + remaining checklist, editable AI budget, Resume/Reschedule/Restart.
*Scheduled*: scheduled time, Run Now, editable config.
*Interrupted*: blocking issue front-and-center — error log, offending samples, full AI attempt history — inline metadata/mapping editor (job-scoped override + optional "also update committed schema"), then Resume/Restart.

---

## 8. One-day build order

| Block | Build | Why first |
|---|---|---|
| Morning 1 | DuckDB pipeline as pure Python (import→map→validate→export, hardcoded schema) | One file transforming end-to-end; everything else is chrome around this |
| Morning 2 | SQLite models + FastAPI CRUD + wizard happy path (steps 1–4, no AI) | Schemas exist, commit works |
| Early PM | Watcher + resolver Tiers 1–2 + orchestrator + SSE + inbox page | Drop a file, watch it run — the core demo works here |
| Mid PM | Nemotron via NemoClaw: infer-schema (Step 0 / inbox), Tier-3 classify, lite repair | AI assist + healing (fallback mode) live |
| Late PM | OpenShell + OpenClaw repair path; interventions timeline; command-center feed & charts | The showcase layer |
| If time | Held-output flow, promote-fix-to-schema, scheduled jobs | Nice-to-haves |

Cut entirely for the day: registration flow (seed one user), master-schema versioning UI, multi-file joins (mention as roadmap).

**Demo script (5 min, three files):**
1. Drop a known vendor's CSV → routing rule → auto-run → output, hands never touch keyboard. Activity feed narrates.
2. Drop the same vendor's file with a renamed column → fingerprint misses → agent classifies, proposes schema v2 → run → a validation fails mid-job → sandboxed agent patches the mapping live, diff on screen → finished.
3. Drop a brand-new vendor's file → escalates to Inbox → "Create new from file" opens the wizard fully pre-filled → review, commit, rule minted → next drop from that vendor is Tier-1.

Close: "Every action you saw — inference, repair, all of it — ran on this box. Nothing left the machine, and the sandbox makes that a policy, not a promise."
