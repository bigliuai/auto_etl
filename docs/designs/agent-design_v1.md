# AutoETL — The Agentic Half
**Companion to `etl-design_v4.md` §4–5 · supersedes its three-task sketch**

`etl-design_v4.md` describes the deterministic half in detail and leaves the agentic
half as three named tasks — `triage`, `draft_schema`, `fix_issue` — with a four-tool
surface. That sketch was written when the stack requirement was 2-of-3 and the schema
slice did not exist yet. Both have changed. This document replaces §4's "Agent bridge"
subsection and §5 in full.

Everything else in v4 stands.

---

## 1. What changed, and what it changed

**The hackathon rule moved from 2-of-3 stacks to 1-of-3** (2026-08-22). v4 §1 and §5
both lean on the old rule — "Adopting NemoClaw therefore satisfies the 2-of-3
requirement" — and that argument is now void. Both sections should be read as
superseded by §2 below.

**The deterministic half got much better at its own job.** v4 assigned the draft agent
work that is now plain code: `fingerprint.sniff` returns delimiter, encoding, column
count and header hash; `schema_service._columns_from_sample` builds the field list;
`suggest_filename_pattern` proposes a regex; `find_match` does the three-factor match.
An agent asked to produce those would be guessing at what a function already measures.

What is left for the agents is the residue that genuinely needs judgment. That residue
is smaller than v4 assumed, and sharper.

---

## 2. Stack decision: OpenClaw only

**OpenClaw is the agent runtime. NemoClaw is cut. OpenShell is a stretch goal.**

| Stack | Verdict | Reasoning |
|---|---|---|
| **OpenClaw** | Required | It is the agent runtime; there is no version of this without it |
| **OpenShell** | Stretch | ~20 lines of policy over an architecture that already complies. Real value, but it upgrades a boundary that already exists in code rather than creating one |
| **NemoClaw** | Cut | Alpha, with documented macOS breakage (`infra/README.md`), a model pull that cannot be shortened on the day, and — critically — it buys *convenience*, not capability. Nemotron can be served locally without it |

Under a 1-of-3 rule, judging rewards depth in one stack over breadth across three. The
hours that would go into NemoClaw onboarding go into §5's `preview_expression` and §6's
`try_expression` instead, both of which change what the demo actually does.

### 2.1 The shape survives the sandbox's absence

This is the part that matters, and it is why cutting OpenShell costs less than it looks.

The trust story has two halves:

1. **The agent proposes; the backend applies.** Run-scoped `job_overrides` never touch
   the committed schema. Budget accounting runs outside the agent. The agent holds no
   DB handle and cannot resume a job.
2. **The agent physically cannot reach `app.db` or the network.**

Half 1 is *application architecture*. It already exists — `job_overrides`,
`ai_interventions`, `autonomy.resolve`, the orchestrator seam at `engine._handle_failure`
— and it carries most of the pitch on its own. Half 2 is what OpenShell adds: "cannot,
by construction of the sandbox" rather than "cannot, by construction of our code." A
real upgrade, but a marginal one on top of something already true.

**So the architecture stays OpenShell-shaped whether or not OpenShell ships.** The
following are invariants of this design, not consequences of a sandbox:

- The agent reads file content **only** from `data/samples/<file_id>_head.<ext>` — the
  ~100-line head copy `fingerprint.write_sample` writes. Source files may live anywhere
  under `INGEST_ROOTS`; this copy is why that is safe.
- The agent's only write channel is a proposal into `data/proposals/`.
- Every tool call round-trips through FastAPI, so every agent action lands in `events`
  without the agent cooperating.
- The agent never sees its own retry budget, never applies its own proposal, and never
  resumes a job.

If an hour appears at the end of the day, `infra/openshell/policy.yaml` is that hour,
because there is nothing to refactor first. What must **not** happen is the sandbox's
absence loosening any of the four bullets above — handing the agent a DB connection
because nothing is stopping it now is where the pitch would actually die.

### 2.2 One seam, three modes

`backend/app/agent/bridge.py` already defines the insulation, and it is now the
permanent arrangement rather than a fallback:

```
AUTOETL_AGENT_MODE=stub     canned proposals from fixtures/proposals/, keyed by
                            task + issue_key. No model, no network. Tests and the
                            tight edit loop.
                    direct  OpenAI-compatible endpoint (local Ollama, or NVIDIA
                            Cloud NIM) with the same prompt templates. THE DEFAULT.
                    bridge  real OpenClaw sub-agents. Optional; OpenShell only
                            matters here.
```

All three return the same validated proposal JSON, so the orchestrator,
`ai_interventions`, `job_overrides` and the diff cards cannot tell them apart.

---

## 3. Three agents

v4 named `triage`, `draft_schema`, `fix_issue`. This design names **`identify`**,
**`map`**, **`repair`**.

`triage` is dropped. Its job — choosing between two committed input schemas the
deterministic matcher found equally plausible — is rare, and being wrong means an
entire run of silently wrong data under a schema someone already approved. That is a
human decision, surfaced as a `needs_review` inbox row, not a model call. v4's own
diagram called it "thinnest task — cut this first."

`draft_schema` is split in two. The reasoning is in §4.1.

```mermaid
flowchart TB
    F(["file added via /inbox/add"]) --> FP["fingerprint · sniff + write_sample<br/>delimiter · encoding · ncols · header_hash"]
    FP --> M{"find_match — pattern<br/>+ structure + file_format"}

    M -->|"exactly 1"| JOB(["create job"])
    M -->|"2 or more"| HUM(["needs_review — a human picks"])
    M -->|"zero"| ID

    subgraph AG ["the agentic half · reads data/samples · writes data/proposals"]
        ID["<b>1 · identify</b><br/>which master · vendor · patterns<br/>· column alignment"]
        MAP["<b>2 · map</b><br/>one DuckDB expression per<br/>master field, checked as it goes"]
        RP["<b>3 · repair</b><br/>a failed step → a new expression<br/>that also holds for the old rows"]
    end

    ID --> AL[/"alignment proposal"/]
    AL --> RV1["backend validates · human reviews in Studio"]
    RV1 --> MAP
    MAP --> PR[/"mapping proposal"/]
    PR --> RV2["backend re-checks every expression itself"]
    RV2 --> ST["Schema Studio — human commits"]
    ST --> JOB

    JOB --> ENG["ETL engine"]
    ENG -.->|"StepError"| RP
    RP -.->|"proposal → orchestrator applies → re-runs the step"| ENG

    classDef agent fill:#fef3d0,stroke:#c78a00,color:#1a1a1a
    classDef det fill:#dfeaff,stroke:#3b6fd4,color:#1a1a1a
    class ID,MAP,RP agent
    class FP,M,RV1,RV2,ST,ENG,HUM det
```

| Agent | Fires when | Produces | Runs against |
|---|---|---|---|
| `identify` | `find_match` returns zero, or a human clicks New-from-sample | master choice, vendor, filename patterns, **column alignment** | the sample head |
| `map` | `identify` is approved, or `↻` / `💬` on one Studio row | one expression per master field | the sample head |
| `repair` | any `StepError`, and the autonomy policy allows | one patch: metadata, mapping, or precondition | **this job's real data** |

---

## 4. Agent 1 · `identify`

**The question:** this file matches no committed input schema. What is it, what should
it become, and which of its columns feeds which output field?

### 4.1 Why this is separate from `map`

v4 had one `draft_schema` task emit metadata, fields, master choice *and* all the
mappings. Splitting it buys three things:

- **Context size.** Choosing a master is a classification over *every* committed master
  (names, descriptions, full field lists). Writing 38 expressions needs *one* master's
  fields and a long tool-using loop. Bundling them means carrying the rejected masters
  through every iteration of the expensive half.
- **Review order.** The human confirms the target before the model spends 38
  generations mapping into the wrong one.
- **An artifact between them** — §4.3, the reason this split is worth a section.

### 4.2 What is context, and what is a tool

Almost everything `identify` needs fits in the prompt, and pushing it there beats a tool
call that always returns the same thing:

- the fingerprint, plus `fingerprint.describe(fp)`'s half-sentence
- the input field list with the ≤3 sample values per column already stored in
  `input_fields.sample_values_json`
- every committed master: name, description, and per field `name`, `description`,
  `dtype`, `regex`, `required`, `example_value`

`master_fields.description` and `example_value` are the highest-signal context in the
whole system — v4 §3.7 says so, and it is the difference between a right and a wrong
date-format guess.

**Tools:**

| Tool | Signature | Why it exists |
|---|---|---|
| `read_sample` | `(file_id, lines=50) → text` | The one thing context cannot pre-chew: a two-row preamble, a header on line 3, ragged rows, a headerless file needing invented names. Reads `data/samples/` only |
| `list_masters` | `() → [{id, name, description}]` | The index. With three masters, inline it in the prompt instead; this earns its place at fifteen |
| `get_master` | `(master_id) → {…, fields: [...]}` | Full field list for the candidate only, not for every master |
| `test_filename_pattern` | `(pattern) → {valid, matches: [filename], total}` | Runs a proposed regex against `inbox_files`. The only `identify` output with blast radius beyond its own draft: a greedy pattern silently claims another vendor's feed once committed. The Studio already gives humans this tester — the agent gets the same one |
| `write_proposal` | `(task, body) → path` | The only write channel |

### 4.3 The alignment — the part that is new

`identify` emits, for each master field it can source, **which input columns feed it**:

```json
"alignment": [
  {"master_field": "full_name",  "source_fields": ["f_name", "l_name"],
   "confidence": "high", "note": "two name columns, no combined one"},
  {"master_field": "dob",        "source_fields": ["dob_raw"],
   "confidence": "high", "note": "8-digit, sample 03141985 reads MMDDYYYY"},
  {"master_field": "plan_code",  "source_fields": [],
   "confidence": "high", "note": "no plan column in this feed; optional field"}
]
```

`agent-architecture.md`'s third diagram names a failure with no owner: *wrong column,
right shape* — a `dob` mapped off `admit_date` parses, passes `^\d{4}-\d{2}-\d{2}$`,
exports clean, and is wrong. Nothing catches it today.

Making the alignment an explicit artifact gives that failure three owners at once:

1. **`map` narrows to a checkable job.** Given the alignment, its task is format
   transformation over named columns — not a semantic search it can quietly lose.
2. **The human reviews the semantic decision on its own**, before any SQL exists to
   distract from it. Sixteen alignment rows read faster than sixteen expressions.
3. **The backend can check the two against each other.** See §9: store the declared
   source fields alongside the expression, and assert at `set_mapping` time that the
   expression references what the alignment claimed. Agent says `f_name + l_name`, the
   expression reaches for `m_name` → caught deterministically, at draft time, with no
   model involved.

That third point is the whole reason the artifact is worth storing rather than merely
passing between two prompts.

---

## 5. Agent 2 · `map`

**The question:** given this alignment, what DuckDB expression turns those input columns
into a value this master field will accept?

**Context:** one master's fields (`name`, `description`, `dtype`, `regex`, `required`,
`example_value`), the input field list with sample values, the alignment from §4.3, and
the schema's `precondition_sql`.

| Tool | Signature | Status |
|---|---|---|
| `check_expression` | `(schema_id, expression) → {ok, error, preview}` | **Exists.** `duckdb_util.check_expression`, already behind `POST /mappings/check` |
| `preview_expression` | `(schema_id, expression, master_field, rows=20) → {values, verdicts, pass, fail}` | **New — see §5.2** |
| `read_sample` | `(file_id, lines=50) → text` | Shared with `identify` |
| `write_proposal` | `(task, body) → path` | Shared |

### 5.1 The iterate-on-syntax loop

`check_expression` is the existing retry loop, and it is stronger than "syntax check"
suggests. It runs DuckDB `PREPARE`, so it catches unknown columns and unknown functions
as well as bad syntax, and it binds every column as `VARCHAR` because that is how IMPORT
reads them — meaning `TRY_CAST(paid_amt AS DECIMAL(12,2))` is not rejected for a column
DuckDB would have sniffed as `DOUBLE`. It also binds against the *file's own reader*
rather than a bare column list, so a vendor header of `Member Nbr` still checks against
the legal identifier `member_nbr` the expressions are written against.

An expression that will not pass `check_expression` is never proposed. v4 §4's rule
stands: anything that fails is demoted to `confidence: low` with a `TODO` body rather
than stored as silently broken SQL, and the backend re-checks every expression itself on
receipt — the agent's own claim that it checked is not evidence.

### 5.2 `preview_expression` — the tier-1 upgrade

`check_expression` answers *"does this parse"* and previews **row 1** of the sample.
`agent-architecture.md` already names the consequence: *"Tier 1 is cheap and currently
underused — almost everything falls through to tier 2."*

`preview_expression` answers the question that actually matters at draft time: **does
this produce the right shape** — by running the expression over 20 sample rows and
returning each output value *with its verdict against the target master field's regex*:

```json
{"rows": 20, "pass": 18, "fail": 2,
 "values": [{"in": {"dob_raw": "03141985"}, "out": "1985-03-14", "ok": true},
            {"in": {"dob_raw": ""},         "out": null,         "ok": false}],
 "regex": "^\\d{4}-\\d{2}-\\d{2}$"}
```

Row 1 is not enough, and rarely for interesting reasons: row 2 is where the blank, the
negative in parentheses, and the two-digit year live. Moving those from a failed run at
09:41 to a revision at draft time is the cheapest correctness win in the design.

### 5.3 One field at a time

`map` writes and checks **one expression per turn**, not 38 followed by one verification
pass.

Beyond the obvious — a per-field failure stays contained — that loop iteration *is* the
Schema Studio's `↻` regenerate button and its `💬` per-field instruction box (v4 §2.2).
Building the agent field-at-a-time means both UI affordances are the same code path with
a different entry point, and `POST /mappings/{id}/regenerate` is a one-iteration call
rather than a second implementation.

**Not a tool: `list_functions()`.** The DuckDB function vocabulary (`CONCAT`, `INITCAP`,
`SPLIT_PART`, `REPLACE`, `TRY_CAST`, `strptime`, `regexp_replace`, …) belongs in the
system prompt. A tool call that always returns the same static list is a wasted turn on
every single field.

---

## 6. Agent 3 · `repair`

**The question:** this step failed. What patch fixes it **without breaking the rows that
already worked**?

The trigger is a `StepError` reaching `engine._handle_failure` — the seam that today
takes the `INTERRUPTED` branch unconditionally. `errors.classify` has already assigned
an `ErrorClass` and `errors.issue_key` has already composed
`<step>:<field or empty>:<error_class>`.

### 6.1 Evidence

`validator._failure_report` already assembles most of the bundle for the VALIDATE case:
`field`, `rows_checked`, `rows_failed`, `nulls`, `regex`, `offending` (≤5 output values),
`expression_sql`, `error_class`. `agent/context.py` composes the rest:

- `issue_key`, `step`, `field`, `error_class`, `attempt_no`
- `errors.first_line(exc)` — DuckDB's first sentence, not the caret block pointing into
  SQL nobody typed
- the current value of whatever would be patched (expression, delimiter, precondition)
- **the raw input values behind the offending outputs** — promised by `validator`'s
  docstring and by `agent/context.py`'s, and currently gathered by neither
- the master field's `regex`, `dtype`, `example_value`
- the prompt template version, recorded into `ai_interventions.evidence_json` so a bad
  fix at the venue is traceable to the exact prompt that produced it

| Tool | Signature | Why |
|---|---|---|
| `try_expression` | `(job_id, field, expression) → {parses, error, rows_total, rows_pass, rows_fail, failures[5]}` | **The centerpiece — §6.2** |
| `peek_rows` | `(job_id, columns, where, limit=10) → rows` | The raw source behind the failing rows. A data-shaped bug cannot be fixed without seeing the data |
| `resniff_file` | `(job_id) → fingerprint` | A deterministic re-read for metadata fixes — §6.4 |
| `get_attempts` | `(job_id, issue_key) → [{attempt_no, new_value, outcome, rationale}]` | What has already been tried on this issue, and how it went |
| `write_proposal` | `(task, body) → path` | Shared |

### 6.2 `try_expression` — "must still work for the old rows", enforced

The requirement that a repair hold for previously-good data is the one thing a prompt
cannot deliver on its own. `try_expression` makes it mechanical: it runs the candidate
against **this job's real imported table**, every row, and reports how many now pass the
master field's regex and what the survivors look like.

It is cheap because the data is already there — `work.duckdb` sits in
`data/runs/<job_id>/` with `kept` and `mapped` materialised, and `mapper._column_sql`
already knows how to wrap one expression for one field.

Two consequences beyond correctness:

- **The agent verifies before it proposes**, so a proposal arrives having already been
  tested against 12,003 rows rather than reasoned about.
- **The retry budget starts meaning something sharper.** `consumed(issue_key)` counts
  `ai_interventions` rows with `outcome='failed'` — patches that were applied and still
  broke. With self-verification those become rare, and a budget of 2 stops reading as
  "two guesses" and starts reading as "two genuinely different theories."

### 6.3 `peek_rows` — a deliberate, bounded exception

Every other tool in this design keeps the agent inside `data/samples`. `peek_rows` does
not: it reads the job's real data.

Take the exception knowingly rather than discover it at 4pm. Bound it and record it:

- ≤10 rows, always
- only the input columns the failing expression actually references
- only for the job currently interrupted
- the returned rows land verbatim in `ai_interventions.evidence_json`, so what the agent
  saw is auditable after the fact

The alternative — repairing a cast error while forbidden from looking at the value that
would not cast — is not a real alternative.

### 6.4 Metadata fixes stay grounded

The sabotaged-file demo's first beat is a delimiter fix: metadata says `|`, the file is
TAB. That value is **not a judgment call** — `fingerprint.sniff` measured it at intake
and `inbox_files.fingerprint_json` has been holding the right answer the whole time.

Having a model guess at something already measured is the kind of thing a judge notices.
`resniff_file` keeps the beat and removes the guess: the agent diagnoses *that the
delimiter is the cause*, calls the tool, reads `\t` off a real measurement, and proposes
it. Agentic and correct, rather than agentic and lucky.

The same holds for `encoding_error` and `column_count`.

### 6.5 What `repair` does not do

**It does not resume the job.** The proposal goes to `agent/orchestrator.py`, which
validates it, checks the budget, applies it per `autonomy.resolve`'s mode, writes
`ai_interventions` + `job_overrides`, emits the `ai_fix` job event, and re-enters at
`engine.RESUME_FROM[step]` — which is why a VALIDATE failure resumes at MAP, since the
`mapped` table built from the failed expression has to be rebuilt before the check can
say anything new.

The moment the agent can resume itself, Review-first becomes advisory, the autonomy dial
becomes a sentence in a prompt, and §2.1's invariants stop being invariants.

**It does not touch the committed schema.** Every patch lands in `job_overrides`,
scoped to this run — `job_service.run_context` overlays them at read time. The next
vendor file starts from the committed schema and has to earn its own repair. Promotion
into the schema is a separate, audited human action that bumps the version.

---

## 7. The tool surface

Nine tools, four of which exist:

| Tool | `identify` | `map` | `repair` | Status |
|---|:--:|:--:|:--:|---|
| `read_sample` | ● | ● | | reads `data/samples/` — new endpoint, trivial |
| `list_masters` | ● | | | `schema_service.list_masters` exists |
| `get_master` | ● | | | `schema_service.get_master` exists |
| `test_filename_pattern` | ● | | | new; `_any_pattern_matches` exists |
| `check_expression` | | ● | | **exists** — `POST /mappings/check` |
| `preview_expression` | | ● | | **new** — §5.2 |
| `try_expression` | | | ● | **new** — §6.2 |
| `peek_rows` | | | ● | **new** — §6.3 |
| `resniff_file` | | | ● | new; `fingerprint.sniff` exists |
| `get_attempts` | | | ● | new; reads `ai_interventions` |
| `write_proposal` | ● | ● | ● | new — the only write channel |

All of them mount under `backend/app/api/routes/agent_tools.py`, which is why every
agent action reaches the `events` audit table without the agent's cooperation.

**`map` and `repair` are nearly the same agent** — same output (a DuckDB expression for
one master field), same shape of reasoning, differing only in evidence and in which
table they verify against. Consider one prompt template with two evidence blocks; it
halves the prompt-tuning surface at the venue. Keep them two distinct *tasks* across the
bridge regardless, so budget accounting and autonomy routing stay separate.

---

## 8. Proposal schemas

Strict, validated at the bridge before anything downstream sees them
(`backend/app/models/proposals.py`). A proposal that fails validation is a `failed`
attempt, not a 500.

```jsonc
// identify
{"task": "identify", "file_id": 17,
 "vendor": "acme", "master_schema_id": 3, "confidence": "high",
 "filename_patterns": ["^acme_claims_\\d{4}\\.csv$"],
 "field_names": null,                       // non-null only for headerless files
 "alignment": [ /* §4.3 */ ],
 "rationale": "Header carries member/claim columns; 38 of 42 map to claims_master."}

// map — one per master field
{"task": "map", "input_schema_id": 12, "master_field_id": 43,
 "expression_sql": "strptime(dob_raw,'%m%d%Y')::DATE",
 "source_fields": ["dob_raw"],              // must agree with §4.3's alignment
 "confidence": "high",
 "rationale": "8-digit MMDDYYYY, verified on 20 sample rows (20/20 match the regex)."}

// repair
{"task": "repair", "job_id": 93, "issue_key": "validate:dob:regex_fail",
 "target_type": "mapping", "target_id": "mappings.43",
 "new_value": "strptime(dob_raw,'%m%d%Y')::DATE",
 "verified": {"rows_total": 11204, "rows_pass": 11204, "rows_fail": 0},
 "rationale": "Source dates are MMDDYYYY with no separators; TO_DATE expects a parseable literal."}
```

`target_type` and `target_id` use the existing addressing vocabulary
(`TargetType` enum; `input_schemas.<column>` or `mappings.<master_field_id>`), validated
against an allowlist before apply. `verified` carries `try_expression`'s result so the
diff card can show what the agent actually tested, and so a fix that shipped without
verification is visible as such.

---

## 9. The one schema change

```sql
ALTER TABLE mappings ADD COLUMN source_fields_json TEXT;   -- {"fields": ["f_name","l_name"]}
```

The input columns this expression is *supposed* to read, carried from §4.3's alignment.

Its purpose is the check, not the record. At `set_mapping` time, extract the input-field
names the expression actually references and compare them with what the alignment
declared. A mismatch is caught at draft time, deterministically, with no model involved
— and it is the only mechanism in the design that catches a right-shaped value drawn
from the wrong column.

Null for any mapping a human wrote by hand: a person editing the grid is declaring
intent directly, and there is no second claim to check them against.

---

## 10. Where wrongness gets caught — revised

`agent-architecture.md`'s third diagram, with the two additions this design makes:

| Tier | When | Catches | Mechanism |
|---|---|---|---|
| 0 | draft | expression reaches for a column the alignment never claimed | §9's `source_fields_json` comparison — **new** |
| 1a | draft | syntax, unknown column, unknown function | `check_expression` (`PREPARE`) |
| 1b | draft | right syntax, wrong output shape | `preview_expression` over 20 rows + regex — **new** |
| 2 | run | regex failure, NULL in a required field | VALIDATE, on the mapped table |
| 3 | repair | a fix that breaks rows which previously passed | `try_expression` over the full table — **new** |

Tier 0 is the one with no prior owner. Tiers 1b and 3 are the two that move work off the
critical path of a live run and onto the draft bench, where a failure is a badge in a
grid instead of a stopped job.

**Still uncaught:** an alignment that is wrong *and* internally consistent — the agent
believes `admit_date` is the date of birth and writes an expression that faithfully
reads `admit_date`. Tier 0 confirms the expression matches the claim; nothing confirms
the claim. That is what the human review step in Schema Studio is for, and why §4.1
puts the alignment in front of a person *before* thirty-eight expressions are generated
to distract from it.

---

## 11. Build order

Slots into `etl-design_v4.md` §6 without moving anything else. Every step is demoable.

1. **`agent_tools.py` + `write_proposal` + `bridge` in `stub` mode.** Fixture proposals
   replay through the orchestrator. No model anywhere. *(The fix-it loop becomes
   unit-testable before a model exists.)*
2. **`repair`, end to end, `stub` first then `direct`.** `orchestrator.handle` at
   `engine._handle_failure`, budget accounting over `ai_interventions`, apply into
   `job_overrides`, re-enter at `RESUME_FROM`. Then `try_expression` and `peek_rows`.
   *(Demoable: the sabotaged file heals itself, and the timeline shows what was
   verified.)*
3. **`map`.** `preview_expression`, the one-field-at-a-time loop, and the Studio's `↻`
   and `💬` falling out of it for free. *(Demoable: unknown vendor → 38 expressions →
   reviewed → committed.)*
4. **`identify`.** Master choice, vendor, patterns, alignment; `source_fields_json` and
   its tier-0 check. *(Demoable: the whole intake path with no human before the review
   screen.)*
5. **OpenShell, if the hour exists.** Policy file only — the architecture already
   complies, so this is configuration, not refactoring. Remember the egress allowance
   for the tool endpoint: "no network" and "tools are HTTP calls to the host" have to be
   reconciled explicitly, and a judge will probe it.

Keep prompts as versioned template files (`agent/prompts/<task>.v<n>.md`) so they can be
tuned at the venue, and record the version in `evidence_json`.

---

## 12. Deliberate cuts

- **`triage`** — §3. Ambiguity between two committed input schemas goes to a human.
- **NemoClaw** — §2. Nemotron is served directly; `direct` mode is the default.
- **`list_functions()`** — §5.3. The vocabulary is prompt content, not a tool.
- **Agent-authored master schemas.** v4's `POST /schemas/master/draft-from-spec`. A
  master schema is the company's own definition of its data; an agent drafting one is
  the least defensible model call in the system, and the least often needed.
- **Multi-file reasoning.** One file, one job, one alignment. Joins are out of scope in
  v4 and stay out here.
