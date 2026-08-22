"""Process config: filesystem roots, auth tuning, and the agent bridge endpoint.

Paths are resolved from the repo root, overridable by env var (AUTOETL_DATA_DIR):

    data/app.db          the SQLite metadata DB (+ -wal / -shm alongside it)
    data/inbox/          default folder the picker opens at (§2.1)
    data/samples/        agent-readable file heads   — sandbox READ scope
    data/proposals/      agent proposal drops        — sandbox WRITE scope
    data/runs/<job_id>/  work.duckdb, output.parquet, sample.csv, run.log

All runtime state under one root: `rm -rf data/*` is a clean demo reset, and the
sandbox policy in infra/openshell/policy.yaml is expressed against these same paths.

The autonomy dial (autonomy, retry_budget) is the one thing the UI can change at
runtime; it lives in the `default_settings` table, not here — §3.3. The roots above are
deliberately NOT settings: infra/openshell/policy.yaml grants the agent's sandbox scopes
against these same literal paths.

Source files are a different matter — /inbox/add takes any path under INGEST_ROOTS,
which is safe precisely because the agent never reads a source file. It only ever sees
the ~100-line head copy written into data/samples/, so where the original lives is
outside the sandbox policy's concern entirely.

Everything here is a module constant read from the environment at import. No
pydantic-settings: requirements.txt is pinned so the GB10 resolves identically, and
BaseSettings moved to a separate package in pydantic v2 — not worth a new pin for
a handful of env lookups.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    if not raw:
        return default
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (REPO_ROOT / p).resolve()


# ---------------------------------------------------------------- filesystem roots

DATA_DIR = _env_path("AUTOETL_DATA_DIR", REPO_ROOT / "data")

DB_PATH       = DATA_DIR / "app.db"
INBOX_DIR     = DATA_DIR / "inbox"
SAMPLES_DIR   = DATA_DIR / "samples"
PROPOSALS_DIR = DATA_DIR / "proposals"
RUNS_DIR      = DATA_DIR / "runs"


def ensure_dirs() -> None:
    """Create the data tree. Called at startup and by scripts/init_db.py."""
    for d in (DATA_DIR, INBOX_DIR, SAMPLES_DIR, PROPOSALS_DIR, RUNS_DIR):
        d.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- intake

# /inbox/add and /fs/list will only touch paths under these roots. Without the bound
# they are an arbitrary-file-read API for anyone holding a session: the ETL engine runs
# in-process, outside the OpenShell sandbox, so nothing else limits what it can open.
# Defaults to data/inbox, NOT data/. The wider root looks convenient and is a trap: the
# data tree also holds app.db (plus its -wal/-shm sidecars), data/runs, and data/samples,
# and every ingest writes a fresh file into data/samples. Rooting here means a recursive
# add of the root ingests the database and then feeds on its own output — the sidecars
# mutate constantly, so each pass hashes differently and inserts again.
INGEST_ROOTS = [_env_path("AUTOETL_INGEST_ROOT", INBOX_DIR)]

# One folder add creates one job per file. The cap is what keeps a mis-aimed pick — a
# home directory, / — from turning into hundreds of feed cards.
SCAN_MAX_FILES = int(os.environ.get("AUTOETL_SCAN_MAX_FILES", "25"))

# Each job runs its own DuckDB instance, so a folder of 20 files must not start 20 at
# once. Workers drain jobs.status='queued' (§3.11) this many at a time.
JOB_CONCURRENCY = int(os.environ.get("AUTOETL_JOB_CONCURRENCY", "2"))


# ---------------------------------------------------------------- auth

SESSION_COOKIE = "autoetl_session"
SESSION_TTL_HOURS = int(os.environ.get("AUTOETL_SESSION_TTL_HOURS", "12"))

# Cookies go out with Secure=False so the demo works over plain http on localhost.
# Set AUTOETL_COOKIE_SECURE=1 behind TLS.
COOKIE_SECURE = os.environ.get("AUTOETL_COOKIE_SECURE", "") == "1"

# scrypt work factors. n=2**14 keeps a login around ~50 ms on both target machines —
# slow enough to matter against an offline crack, fast enough that the demo's login
# feels instant. Stored per-hash, so raising this later doesn't invalidate old rows.
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1

# 4 while building, so test accounts can be "test". Raise before this is in front of
# anyone — override without a code change via AUTOETL_MIN_PASSWORD_LENGTH.
MIN_PASSWORD_LENGTH = int(os.environ.get("AUTOETL_MIN_PASSWORD_LENGTH", "4"))


# ---------------------------------------------------------------- MongoDB side challenge

# SQLite remains the transactional source of truth for application state. When this
# switch is on, immutable audit events are also mirrored into local MongoDB Community
# Edition so agent evidence is queryable as natural JSON documents.
MONGODB_ENABLED = os.environ.get("AUTOETL_MONGODB_ENABLED", "") == "1"
MONGODB_URI = os.environ.get("AUTOETL_MONGODB_URI", "mongodb://127.0.0.1:27017")
MONGODB_DATABASE = os.environ.get("AUTOETL_MONGODB_DATABASE", "autoetl")
