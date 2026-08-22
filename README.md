# AutoETL

Local always-on business agent: point it at a file or a folder and vendor files become
clean, validated, schema-mapped data. The human reviews; the agent drafts, runs, and self-corrects.

Design of record: [docs/designs/etl-design_v4.md](docs/designs/etl-design_v4.md).

## Layout

```
backend/            FastAPI — the deterministic half (§4)
  app/
    main.py         app factory, router mount, WS, lifespan (scheduler)
    core/           config, settings resolution, audit middleware, WS hub, errors
    db/             SQLite *code*: schema.sql (§3), connection (WAL + FK pragma),
                    queries. The database file itself lives at data/app.db.
    models/         Pydantic request/response + the enum catalogue (§3.14)
    api/routes/     inbox · feed · schemas · mappings · jobs · ws
    services/       schema, job state machine, intake, autonomy, retry budget
    etl/            DuckDB pipeline: import → precondition → map → validate → export
    agent/          the bridge (§4) + agent-facing tools + versioned prompts
  tests/
frontend/           React SPA — Inbox · Schema Studio · Job Timeline (§2)
  src/
    routes/         one file per route
    components/     inbox · studio · timeline · common
    store/          Zustand: feed cards, active job, active schema
    lib/            REST client, WS client, shared types
data/               runtime state (gitignored)
  app.db            SQLite metadata DB — schemas, jobs, events, interventions
  inbox/            watched drop folder
  samples/          agent-readable file heads — sandbox read scope
  proposals/        agent write scope; the only channel out of the sandbox
  runs/<job_id>/    work.duckdb, output.parquet, sample.csv, run.log
fixtures/demo/      the three pre-staged demo files (§6)
infra/              NemoClaw / OpenShell policy + bring-up (§5)
scripts/            dev runner, DB init, demo seeding
```

## The one structural rule

The agent never mutates application state. Sub-agents write **proposals** to
`data/proposals/`; the backend validates and applies them under the autonomy policy,
and applies them as **job-scoped overrides** — never to a committed schema. Everything
under `backend/app/agent/` is the only code that talks to the agentic half; everything
else is deterministic.

## MongoDB Community Edition

SQLite remains the transactional source of truth and DuckDB remains the ETL engine.
For the MongoDB side challenge, immutable activity and agent audit events are mirrored
as JSON-like documents into a local MongoDB Community Edition `autoetl.audit_events`
collection. This is additive, so MongoDB downtime cannot corrupt or stop a job.

Set `AUTOETL_MONGODB_ENABLED=1`, start local MongoDB, then backfill and verify:

```bash
. env/mac.env
AUTOETL_MONGODB_ENABLED=1 .venv/bin/python scripts/sync_mongo_audit.py
```

Keep the mirror disabled until `mongod` is confirmed on the target machine, then set
`AUTOETL_MONGODB_ENABLED=1`. `/api/health` reports MongoDB status and document count.

## Getting started

The same four commands work on the laptop and on the GB10. The machine is detected;
`PROFILE=mac|gb10` overrides it.

```bash
make setup    # deps, database, seed data, agent stack
make check    # preflight: can this machine actually run the demo?
make dev      # backend :8000 + frontend :3000
make demo     # end-to-end smoke test, asserts the parquet output
make reset    # wipe runtime state and re-seed — safe mid-demo
```

### Developing on a laptop

Full simulation. OpenClaw, OpenShell, and NemoClaw all run on macOS; only local
Nemotron inference is GB10-only, so `env/mac.env` routes inference to NVIDIA Cloud NIM.

Two agent modes, and you want both:

- `AUTOETL_AGENT_MODE=stub` — canned proposals from `fixtures/proposals/`. No Docker,
  no network, deterministic. This is the tight edit loop and the test suite.
- `AUTOETL_AGENT_MODE=bridge` — the real sandbox. Slower, but it is the only thing that
  catches policy violations, tool-permission errors, and proposal-schema drift.

Live in `stub`; run `bridge` before every commit that touches `backend/app/agent/`.

### Competition day

```bash
git clone <repo> && cd auto_etl && make setup && make check && make demo
```

Everything the GB10 needs is either in the repo or installed by that one command.
The pre-event checklist that makes it true — vendored wheels, prebuilt frontend,
captured proposal fixtures — is in [infra/README.md](infra/README.md). Rehearse the
clone at least once before the day.
