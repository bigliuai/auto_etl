# Agentic-half bring-up and transfer to the GB10 (§5)

NemoClaw runs OpenClaw inside OpenShell, with Nemotron served locally on the GB10.

- `nemoclaw/`  — onboarding commands and config
- `openshell/` — the sandbox policy: read-only data/inbox + data/samples,
  write-only data/proposals, no app.db, no data/runs, no network egress
- `openclaw/`  — sub-agent definitions (triage, schema-draft, fix-it) and their toolset

## Transfer

Development happens on a laptop; the demo runs on the Dell Pro Max / GB10. The
transfer is a clone and one command — **never** a copy of a working directory:

```bash
git clone <repo> && cd auto_etl
make setup && make check && make demo
```

`make setup` detects the GB10, installs from `vendor/wheels` offline if present, uses
the prebuilt `frontend/dist` instead of running npm, creates and seeds the database,
and tells you the NemoClaw command to run. `make check` then verifies GPU, Docker,
ports, fixtures, and deps before you trust any of it.

### Pre-event checklist (do these on the laptop, days before)

- [ ] `make vendor` — download Linux aarch64 wheels into `vendor/wheels`, commit them.
      Venue wifi is the most reliable point of failure at any hackathon.
- [ ] `make build-frontend && git add -f frontend/dist` — takes npm off the critical
      path on the day. `frontend/dist` is gitignored for normal development, so the
      `-f` is deliberate.
- [ ] Capture real proposals from a `bridge` run into `fixtures/proposals/` so the stub
      replays what the model actually produced, not what you guessed it would.
- [ ] Commit the three demo files to `fixtures/demo/` — `make check` fails without them.
- [ ] `nvm alias default 24` (see the Node clash below).
- [ ] **Get an `NVIDIA_API_KEY` and put it in `.env.local`.** Cloud `nvidia-nim` is the
      default provider and the fallback if local inference misbehaves on the day.
      Signing up at the venue on shared wifi is not a plan.
- [ ] Rehearse: clone into a throwaway directory and run the three commands cold.
- [ ] Confirm which inference option to pick at NemoClaw onboarding on the GB10, and
      how long the Nemotron model pull takes. That download is the one step you cannot
      shorten on the day — start it first, in parallel with everything else.

## The privacy router (say this to the judges)

The agent inside the sandbox never talks to a provider. It addresses `inference.local`;
OpenShell intercepts that traffic on the host and forwards it to the selected provider,
so **provider credentials stay on the host and the sandbox never receives an API key.**

That is a stronger claim than §5 of the design currently makes, and it holds even when
inference is routed to the cloud: the sandbox has no egress and no secrets either way.
With local Nemotron on the GB10, nothing leaves the box at all.

Corollary: the macOS breakage is this router's plumbing — `inference.local` is missing
from the sandbox `/etc/hosts` on Apple Silicon (NemoClaw#260), which is why local Ollama
is unreachable from inside the sandbox there but cloud NIM works fine.

`.venv/` and `node_modules/` hold architecture-specific binaries (duckdb, watchdog,
esbuild) and are gitignored for that reason — copying them from macOS to aarch64
Linux fails in ways that look like application bugs. Reinstall on the target.

State is regenerable, so nothing under `data/` needs to travel. If you do want to
carry a demo session over, `cp -r data/` after a clean shutdown — SQLite files are
byte-portable across platforms, but copy them checkpointed, not mid-WAL.

## What differs between the two machines

The agentic half *does* run on macOS. OpenClaw is a Node app (macOS 14+, Node 22+);
OpenShell lists macOS/Apple Silicon as a supported host, enforcing isolation inside the
Docker Desktop Linux VM rather than the host kernel; NemoClaw works on Apple Silicon
with Docker Desktop. **The one thing that does not work is local Nemotron inference** —
Apple Silicon has no CUDA, and NemoClaw's pipeline routes to NVIDIA GPUs.

| | Laptop | GB10 |
|---|---|---|
| OpenClaw sub-agents | ✅ native | ✅ |
| OpenShell sandbox + policy | ✅ via Docker Desktop VM | ✅ host kernel |
| NemoClaw | ✅ early preview | ✅ `setup-spark` |
| Inference | NVIDIA Cloud NIM | **local Nemotron** |
| Backend / ETL / SPA | identical | identical |

So the real difference is one line of NemoClaw config: where inference comes from.
Everything you exercise locally — sandbox policy, proposal round-trips, tool
permissions, the audit trail — behaves the same on the GB10.

**Caveat: the local-first pitch is a GB10 property, not a laptop one.** Cloud NIM sends
context off-device, so §5's "never leaves the device" claim is only true on the target.
Don't develop habits (or demo lines) that assume otherwise.

### Known macOS gaps (NVIDIA/NemoClaw#260, open as of Aug 2026)

- **Ollama local inference is broken in the sandbox** — `inference.local` isn't added to
  the sandbox's `/etc/hosts`. Choose NVIDIA Cloud NIM at onboarding instead.
- **Docker Model Runner bridge** to the sandbox isn't implemented, so that's not an
  Ollama substitute either.
- **No `nemoclaw setup-apple`** command (there is `setup-spark` for the DGX/GB10 side) —
  Docker socket detection and DNS fixes are manual.
- **Node version clash:** NemoClaw wants 24, OpenShell wants 22; switching nvm versions
  makes the `nemoclaw` command vanish from PATH. Fix with `nvm alias default 24`.

NemoClaw has been in early preview since March 2026 and is explicitly not production
ready — re-check this list against the tracker before relying on any of it.

## Portability rules that keep it that way

- **No absolute paths.** Roots resolve from the repo root, overridable by
  `AUTOETL_DATA_DIR` (`backend/app/core/config.py`). The design's `/data/inbox` is a
  deployment choice, not a literal — set the env var on the GB10 if you want it there.
- **Case matters on Linux, not on macOS.** A `filename_pattern` regex or an import
  that works here can fail there. Keep fixture filenames lowercase.
- **`watchdog` uses FSEvents here, inotify there.** Same API, different coalescing
  behavior; the size-stable-for-3s check is what makes the watcher behave the same
  on both — don't remove it as an optimization.
- **Fixtures are committed `binary`** (`.gitattributes`) so line endings and encodings
  survive the trip. The sabotaged demo file only works if its bytes are preserved.
- **Deps are pinned** so the GB10 resolves what you developed against.

## Rehearse the transfer early

Do a throwaway `git clone` into a second directory on day one and run the setup from
scratch. It costs ten minutes and it is the only way to find the thing you installed
by hand and forgot to write down.
