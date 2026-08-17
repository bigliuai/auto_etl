# AutoETL — Detailed Design
**Dell x NVIDIA GB10 Hackathon · One-day build · Local always-on business agent**

An agent watches a drop folder. Files become clean, validated, schema-mapped data with minimal human input. The human is a reviewer, not an operator: the agent drafts schemas, runs jobs, and self-corrects; the UI exists to approve, edit, and audit what the agent did.

---

## 1. System Architecture (everything on the GB10)

```
┌─────────────────────────── Dell Pro Max / GB10 ───────────────────────────┐
│                                                                           │
│  React SPA (localhost:3000)                                               │
│      │  REST + WebSocket (job/feed events)                                │
│      ▼                                                                    │
│  Backend API — FastAPI (localhost:8000)                                   │
│   ├── Auth & audit middleware                                             │
│   ├── Schema service        (CRUD, versioning, commit)                    │
│   ├── Job service           (state machine, scheduler)                    │
│   ├── File watcher          (watchdog on /data/inbox)                     │
│   ├── ETL engine            (DuckDB: import → precondition → map →        │
│   │                          validate → export)                          │
│   └── Agent orchestrator    (draft-schema agent, fix-it agent,            │
│                              retry-budget manager)                        │
│      │                                                                    │
│      ▼                                                                    │
│  Local LLM inference (on-device, OpenAI-compatible endpoint)              │
│  SQLite (app.db: schemas, jobs, events, users)                            │
│  Filesystem: /data/inbox  /data/runs/<job_id>/  /data/samples/            │
└───────────────────────────────────────────────────────────────────────────┘
```

**Why DuckDB for the ETL engine:** the mapping logic your users write *is SQL*. DuckDB executes `CONCAT(INITCAP(f_name), ' ', INITCAP(l_name))` natively, reads CSV/parquet/fixed-width directly, gives you `EXPLAIN`-level syntax checking for free, and runs in-process with zero setup. Your "syntax error highlighting" feature becomes: send the expression to DuckDB with `PREPARE`, surface the error message.

**Stack requirement (2 of 3: OpenClaw / NemoClaw / OpenShell).** Assign each a clean role so the usage is defensible to judges, e.g. one as the agent/orchestration layer (the fix-it and draft agents run through it) and one as the inference/serving layer for the on-device model. Verify each stack's actual API on hackathon morning and keep the orchestrator behind your own thin `agent.run(task, tools, context)` wrapper so you can swap layers without touching app code.

---

## 2. Frontend — Detailed Design

Single-page React app. Three routes plus a modal layer.

```
/            → Inbox            (feed + drop zone + stats)
/schema/:id  → Schema Studio    (review/edit a draft or committed schema)
/job/:id     → Job Timeline     (live job detail, all states)
⌘K           → Agent bar        (optional, cut first if short on time)
```

Global state: one WebSocket connection streams `feed_event` messages; a lightweight store (Zustand) holds `feedCards[]`, `activeJob`, `activeSchema`. Everything else is fetched per-route.

### 2.1 Inbox (`/`)

Layout, top to bottom:

**Header strip** — product name, autonomy dial for the *default* policy (Manual / Review-first / Autopilot·N), two stat chips ("Schemas: 6 committed · 2 drafts", "Jobs today: 4 ✅ 1 ⛔"), and the user chip (fake login is fine).

**Drop zone** — full-width dashed area, also reflects the watched folder. Dropping a file POSTs it to `/inbox/upload`, which is identical to the watcher detecting it. The zone animates into a "fingerprinting…" card immediately so the agent feels alive.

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

```sql
users(id, email, company_domain, created_at)

events(id, ts, actor,               -- 'user:sajil' | 'agent' | 'system'
       verb,                        -- created/edited/committed/deleted/ran/paused/
                                    -- resumed/fixed/interrupted/login/logout
       object_type, object_id,      -- schema/job/mapping/field/session
       detail_json)                 -- diff payloads, error excerpts
-- powers BOTH the activity feed and the audit requirement

master_schemas(id, name, status,            -- draft|committed
               created_by, committed_at)
master_fields(id, master_schema_id, ord, name, description,
              regex, required, dtype)

input_schemas(id, system_name,              -- acme_claims_42_v3 (generated)
              vendor, master_schema_id, version,
              file_format,                  -- csv|parquet|fixed
              delimiter, skip_rows, encoding,
              filename_pattern,             -- regex, used by the watcher
              precondition_sql,
              status,                       -- draft|committed
              autonomy_override,            -- null|manual|review|auto:N
              created_by, committed_at)
input_fields(id, input_schema_id, ord, name, width, dtype_guess)

mappings(id, input_schema_id, master_field_id,
         expression_sql, confidence,        -- high|med|low (agent-set)
         last_edited_by)

jobs(id, input_schema_id, input_path, output_dir,
     status,          -- scheduled|running|paused|interrupted|finished|failed
     autonomy_mode, retry_budget,
     scheduled_for, started_at, finished_at,
     rows_in, rows_out, current_step,
     parent_job_id)   -- set on rerun → fresh output dir, lineage preserved

job_events(id, job_id, ts, kind,    -- step|error|ai_fix|resume|pause|export
           step,                    -- import|precondition|map|validate|export
           payload_json)            -- the timeline renders straight from this

ai_interventions(id, job_id, issue_key,      -- 'map:dob:validation_regex'
                 attempt_no, target_type,    -- metadata|mapping
                 target_id, old_value, new_value,
                 evidence_json, outcome,     -- fixed|failed|reverted
                 ts)
```

Versioning rule on commit: look up `(vendor, master_schema_id, ncols_or_width)`; if a committed row exists, `version = max + 1`.

---

## 4. Backend — API + Services

### REST (prefix `/api`)

```
POST /inbox/upload                 multipart file → returns feed card id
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

### File watcher

`watchdog` on `/data/inbox`. On new file: fingerprint (extension, first-KB sniff of delimiter/width, header row, column count) → test against every committed schema's `filename_pattern` **and** structural metadata (both must agree — this is your "confirm the file really matches" check) → exactly one match ⇒ create job per that schema's autonomy mode; zero or ambiguous matches ⇒ invoke draft agent ⇒ `schema_draft` card.

### ETL engine (per job, a plain state machine)

```
IMPORT → PRECONDITION → MAP (per master field) → VALIDATE (per field w/ regex)
       → EXPORT → FINISHED
any step error → AgentOrchestrator.handle(issue) → retry step | INTERRUPTED
```

Implementation: load input into a DuckDB table (`read_csv` with schema metadata, or a width-splitter for fixed); apply precondition as a filtered view; build one `SELECT <expr AS field, …>` from mappings; validate with `regexp_matches` per required field collecting offending rows; export parquet + a 100-row CSV sample for the UI.

### Agent orchestrator

Two agents, one budget manager.

**Draft agent** (schema creation). Input: file head (~100 lines), fingerprint, list of committed master schemas (names + fields + descriptions). Output: strict JSON — metadata, fields, filename_pattern, chosen master, mappings with per-item confidence. Validate every expression through DuckDB before returning; any that fail syntax get `confidence: low` and a `TODO` expression rather than silently broken SQL.

**Fix-it agent** (runtime). Input: issue key, error excerpt, current metadata/mapping, ≤5 offending output values, the raw input values behind them, sample rows. Output: strict JSON `{target_type, target_id, new_value, rationale}`. Orchestrator applies it, logs an `ai_interventions` row + `ai_fix` job event, re-runs the failed step only.

**Budget manager:** `budgets: dict[issue_key, int]`, initialized to the job's retry budget on first sight of a key, decremented per failed fix, `INTERRUPTED` at zero. New key ⇒ new entry (your reset rule).

Both agents run against the local model through the chosen stack; keep prompts as versioned template files so you can tune them at the venue.

---

## 5. Build Order for the Day

Sequenced so you always have a demoable slice:

1. **Hours 0–2 · Spine.** FastAPI + SQLite schema + DuckDB happy-path ETL as a function; hardcoded schema; CLI-triggered. *(Demoable: file → parquet.)*
2. **Hours 2–4 · Inbox.** Watcher, feed, WebSocket, drop zone, running/done cards. *(Demoable: drop → watch it run.)*
3. **Hours 4–6 · Fix-it agent.** Error capture, agent call, diff events, budget manager, interrupted state + resume endpoint. *(Demoable: broken file heals itself — the money shot.)*
4. **Hours 6–8 · Schema Studio + draft agent.** Two-panel review, confidence badges, syntax check, commit/versioning. *(Demoable: unknown vendor → reviewed → committed → auto-runs.)*
5. **Remaining · Polish.** Job timeline detail view, autonomy dial, master-schema drafting, ⌘K bar, stat chips — in that order; cut from the bottom.

**Pre-stage three demo files:** (1) known vendor, clean → autopilot end-to-end; (2) unknown vendor → draft-review flow; (3) known vendor, sabotaged (wrong delimiter + bad date format) → two self-corrections on the timeline; run it again with budget 1 → interruption → human fix → resume. That's the full narrative in ~5 minutes.

**Deliberate cuts:** real auth (fake user chip), multi-file joins, pause mid-step (pause = stop between steps), fixed-width drag-guides (static rendering only), non-SQL validation types.
