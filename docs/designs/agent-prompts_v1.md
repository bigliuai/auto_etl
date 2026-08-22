# AutoETL — Agent Prompt & Tool Spec
**Companion to `agent-design_v1.md` — that document explains *why* the system splits
into three agents; this one is the concrete build artifact: system prompt, input
message, tool surface, and output schema for each.**

Prompt files under `backend/app/agent/prompts/` currently hold the pre-split stubs
(`triage.v1.md`, `draft_schema.v1.md`, `fix_issue.v1.md`). This doc is the source to
replace them with `identify.v1.md`, `map.v1.md`, `repair.v1.md` per the build order
in `agent-design_v1.md` §11.

All three agents share the same invariants (`agent-design_v1.md` §2.1):
- Read channel: `data/samples/<file_id>_head.<ext>` only (or, for `repair`, the
  current job's real table via `peek_rows`/`try_expression` — a deliberate, bounded
  exception, §6.3).
- Write channel: `write_proposal` only. Every other tool is read-only.
- The agent never applies its own proposal, never touches `app.db`, never resumes a
  job. The backend validates every proposal against a strict Pydantic schema
  (`backend/app/models/proposals.py`) before anything downstream sees it.
- Every tool call round-trips through FastAPI (`backend/app/api/routes/agent_tools.py`),
  so every agent action lands in `events` regardless of bridge mode (`stub` / `direct`
  / `bridge`).

---

## 1 · `identify`

**Fires when:** `find_match` returns zero candidates, or a human clicks "New from
sample" in the inbox.

**Question:** this file matches no committed input schema. What master schema is it,
what vendor is it from, and which of its columns feeds which output field?

### Input message

| Block | Source | Notes |
|---|---|---|
| Fingerprint | `fingerprint.sniff` + `fingerprint.describe(fp)` | delimiter, encoding, ncols, header hash, half-sentence description |
| Input fields | `input_fields.sample_values_json` | field list, ≤3 sample values per column, already stored — no tool call needed |
| Every committed master | `schema_service.list_masters` + per-field detail | name, description, and per field: name, description, dtype, regex, required, example_value |

`master_fields.description` and `example_value` are the highest-signal context in
the system (`agent-design_v1.md` §4.2) — they're what separates a right from a wrong
date-format guess, so they're always inlined, never fetched lazily.

### Tools

| Tool | Signature | Action it performs |
|---|---|---|
| `read_sample` | `(file_id, lines=50) → text` | Reads the file's own head verbatim — the one thing pre-chewed context can't cover: a preamble, a header on line 3, ragged rows, invented names for a headerless file |
| `list_masters` | `() → [{id, name, description}]` | Lists every committed master (usually already inlined; a real tool once the roster grows past a handful) |
| `get_master` | `(master_id) → {…, fields:[...]}` | Full field list for one candidate master only |
| `test_filename_pattern` | `(pattern) → {valid, matches:[filename], total}` | Runs a proposed regex against every filename ever ingested — the only `identify` output with blast radius beyond its own draft; a greedy pattern silently claims another vendor's feed once committed |
| `write_proposal` | `("identify", body) → path` | The only write channel; validates against `IdentifyProposal` and records an `events` row |

### System prompt

```
You match one unrecognized input file to a committed master schema.

You are given the file's fingerprint, its input columns with sample values, and
every committed master schema's fields (name, description, dtype, regex, required,
example_value). Choose the best-fit master and identify the vendor.

For every master field this file can plausibly source, declare which input
column(s) feed it — this is the "alignment," and it is the part a human reviews
before any SQL exists. Leave source_fields empty for a field this file has nothing
for; do not force a mapping that isn't there. Use master_fields.description and
example_value as your strongest signal — they encode conventions (date formats,
enumerations) a column name alone won't tell you.

Propose at least one filename regex. Before including a pattern, call
test_filename_pattern and confirm it does not also match files belonging to a
different vendor's feed — narrow it if it does.

If the sample columns and their values don't fully explain the file's shape (a
preamble, a buried header, no header at all), call read_sample first.

When you are done, call write_proposal with task="identify" and your full
alignment. Do not describe your answer in prose instead of calling the tool.
```

### Output — `IdentifyProposal`

```jsonc
{"task": "identify", "file_id": 17,
 "vendor": "acme", "master_schema_id": 3, "confidence": "high",
 "filename_patterns": ["^acme_claims_\\d{4}\\.csv$"],
 "field_names": null,                       // non-null only for headerless files
 "alignment": [
   {"master_field": "full_name", "source_fields": ["f_name", "l_name"],
    "confidence": "high", "note": "two name columns, no combined one"},
   {"master_field": "dob", "source_fields": ["dob_raw"],
    "confidence": "high", "note": "8-digit, sample 03141985 reads MMDDYYYY"},
   {"master_field": "plan_code", "source_fields": [],
    "confidence": "high", "note": "no plan column in this feed; optional field"}
 ],
 "rationale": "Header carries member/claim columns; 38 of 42 map to claims_master."}
```

Reviewed by a human in Schema Studio before `map` ever runs — narrowing the
"wrong column, right shape" failure class down to a decision a person makes with
16 alignment rows in front of them, not 38 expressions.

---

## 2 · `map`

**Fires when:** an `identify` proposal is approved, or Studio's `↻` (regenerate) or
`💬` (per-field instruction) is used on one row. **One field per turn** — not a
batch of 38 followed by one verification pass.

**Question:** given this alignment, what DuckDB expression turns these input
columns into a value this master field will accept?

### Input message

| Block | Source | Notes |
|---|---|---|
| Target field | `get_master` result, one field | name, description, dtype, regex, required, example_value |
| Input fields | `input_fields` | field list + sample values |
| Alignment row | `identify`'s output, §4.3 | this field's declared `source_fields` |
| Precondition | schema's `precondition_sql` | context only, not editable here |
| DuckDB vocabulary | system prompt, not a tool | `CONCAT`, `INITCAP`, `SPLIT_PART`, `REPLACE`, `TRY_CAST`, `strptime`, `regexp_replace`, … — a static list, so it's prompt content, never a tool call |

### Tools

| Tool | Signature | Action it performs |
|---|---|---|
| `check_expression` | `(input_schema_id, expression, kind) → {ok, error, preview}` | Runs DuckDB `PREPARE` against the file's own reader — catches unknown columns/functions and syntax errors, binds every column as `VARCHAR` (how IMPORT reads them), previews row 1. Same endpoint the Studio's `↻` button calls |
| `preview_expression` | `(input_schema_id, master_field_id, expression, rows=20) → {values, verdicts, pass, fail}` | Runs the expression over up to 20 sample rows and verdicts each output against the field's regex — answers "does this hold across the file," not just row 1 |
| `read_sample` | `(file_id, lines=50) → text` | Shared with `identify`, for cases the stored sample values don't explain |
| `write_proposal` | `("map", body) → path` | Validates against `MapProposal`, records an `events` row |

### System prompt

```
You write one DuckDB expression that maps input columns into a single master
field. You are working one field at a time.

Given the target field ({name}, {dtype}, must satisfy regex {regex}, required:
{required}, example: {example_value}), the alignment's declared source columns
({source_fields}), and sample values for those columns, write an expression using
only the declared source columns — do not reach for a column the alignment didn't
claim.

Before proposing: call check_expression. If it fails (bad syntax, unknown column,
unknown function), revise and check again. Once it parses, call
preview_expression over at least 20 rows. If any row fails the target regex,
read what failed — a blank, a negative in parentheses, a two-digit year — and
revise. Do not propose an expression that has not passed both checks.

If you cannot produce an expression that passes after a reasonable number of
attempts, write confidence "low" and a rationale that says what's blocking it
(e.g. "TODO: needs a lookup table for plan codes") rather than proposing SQL you
know is broken.

Call write_proposal with task="map" when done. source_fields in your proposal
must match the alignment's — the backend checks the two against each other and
that mismatch is caught with no model involved.
```

### Output — `MapProposal`

```jsonc
{"task": "map", "input_schema_id": 12, "master_field_id": 43,
 "expression_sql": "strptime(dob_raw,'%m%d%Y')::DATE",
 "source_fields": ["dob_raw"],              // must agree with identify's alignment
 "confidence": "high",
 "rationale": "8-digit MMDDYYYY, verified on 20 sample rows (20/20 match the regex)."}
```

Never proposed unless it already passed `check_expression`; the backend re-checks
every expression on receipt regardless — the agent's own claim is not evidence.

---

## 3 · `repair`

**Fires when:** a `StepError` reaches `engine._handle_failure` and the autonomy
policy's retry budget for this `issue_key` isn't exhausted.

**Question:** this step failed. What patch fixes it *without breaking the rows that
already worked*?

### Input message (the evidence bundle)

| Block | Source | Notes |
|---|---|---|
| Issue identity | `errors.classify` / `errors.issue_key` | `issue_key = step:field:error_class`, `attempt_no` |
| Error text | `errors.first_line(exc)` | DuckDB's first sentence, not the caret block into SQL nobody typed |
| Current value | schema / mapping / precondition being patched | what's there now |
| Offending values | `validator._failure_report` | ≤5 output values, plus the raw input behind them |
| Target field spec | master field | regex, dtype, example_value |
| Prompt version | recorded into `ai_interventions.evidence_json` | so a bad fix is traceable to the exact prompt that produced it |

### Tools

| Tool | Signature | Action it performs |
|---|---|---|
| `try_expression` | `(job_id, field, expression) → {parses, error, rows_total, rows_pass, rows_fail, failures[5]}` | Runs the candidate against **this job's real imported table**, every row — the centerpiece. Makes "must still hold for old rows" mechanical instead of a prompt instruction |
| `peek_rows` | `(job_id, columns, where, limit=10) → rows` | Reads ≤10 raw source rows behind the failing ones — a deliberate, bounded exception to "samples only": only the columns the failing expression references, only for the job currently interrupted, and the returned rows land verbatim in `ai_interventions.evidence_json` |
| `resniff_file` | `(job_id) → fingerprint` | Deterministic re-measurement of delimiter/encoding/column-count — for metadata fixes, removes the guess: the agent diagnoses *that* the delimiter is wrong, then reads the correct one off a real measurement instead of inventing it |
| `get_attempts` | `(job_id, issue_key) → [{attempt_no, new_value, outcome, rationale}]` | What's already been tried on this issue and how it went — stops the agent repeating a failed theory |
| `write_proposal` | `("repair", body) → path` | Validates against `RepairProposal`, records an `events` row |

### System prompt

```
Step {step} of job {job_id} failed with {error_class} ({issue_key}, attempt
{attempt_no}). Your job is to propose one patch that fixes it — and that still
holds for every row that was passing before.

You are given the error's first line, the current value of what would be patched,
up to 5 offending output values with the raw input behind them, and the target
field's regex/dtype/example. Call get_attempts first — do not propose a theory
already tried and marked failed on this issue_key.

If the cause is a measurable file property — delimiter, encoding, column count —
call resniff_file and use its measured value. Never guess a value that can be
re-read off the file.

If the cause is a mapping or precondition expression, call peek_rows to see the
raw source values behind the failures — you cannot fix a data-shaped bug without
seeing the data. Then call try_expression with your candidate: it runs against
every row in the job's real table, not just the failures. Only write a proposal
once rows_fail is 0, or you have a specific rationale for why the remaining
failures are correct rejections (e.g. genuinely malformed source rows).

Your patch is scoped to this job only (job_overrides) — it never edits the
committed schema. Call write_proposal with task="repair", your verified
try_expression result, and a rationale that states the root cause, not just the
fix.
```

### Output — `RepairProposal`

```jsonc
{"task": "repair", "job_id": 93, "issue_key": "validate:dob:regex_fail",
 "target_type": "mapping", "target_id": "mappings.43",
 "new_value": "strptime(dob_raw,'%m%d%Y')::DATE",
 "verified": {"rows_total": 11204, "rows_pass": 11204, "rows_fail": 0},
 "rationale": "Source dates are MMDDYYYY with no separators; TO_DATE expects a parseable literal."}
```

`target_type`/`target_id` use the existing addressing vocabulary (`TargetType` enum;
`input_schemas.<column>` or `mappings.<master_field_id>`), validated against an
allowlist before apply. `verified` carries `try_expression`'s result so the diff
card shows what was actually tested — a fix that shipped unverified is visible as
such. Applied into `job_overrides` (run-scoped) by `agent/orchestrator.py` per the
autonomy mode; the committed schema is never touched, and the agent never resumes
the job itself.

---

## Build status (as of this doc)

| Piece | Status |
|---|---|
| `models/agent_tools.py`, `models/proposals.py` | Built |
| `services/agent_tools_service.py` — `read_sample`, `test_filename_pattern`, `write_proposal` | Built |
| `api/routes/agent_tools.py` — `identify`/`map`'s 5 tools | Built (`try_expression`, `peek_rows`, `resniff_file`, `get_attempts` — `repair`'s tools — not yet; they need a job's real `work.duckdb` and `ai_interventions`, neither on this branch) |
| `infra/openclaw/agent_tools_mcp.py` | Built — proxies `identify`/`map`'s 5 read tools over MCP; `write_proposal` deliberately excluded (schema differs per task, added by `bridge.py` as a per-call tool instead) |
| `backend/app/agent/prompts/*.v1.md` | Still the pre-split stubs (`triage`, `draft_schema`, `fix_issue`) — replace with `identify.v1.md`, `map.v1.md`, `repair.v1.md` from this doc |
| `backend/app/agent/{bridge,orchestrator,context,tasks}.py` | Stubs — not yet wired to the split |
