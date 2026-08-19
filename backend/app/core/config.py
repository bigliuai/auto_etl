"""Process config: filesystem roots, auth tuning, and the agent bridge endpoint.

Paths are resolved from the repo root, overridable by env var (AUTOETL_DATA_DIR):

    data/app.db          the SQLite metadata DB (+ -wal / -shm alongside it)
    data/inbox/          watched drop folder
    data/samples/        agent-readable file heads   — sandbox READ scope
    data/proposals/      agent proposal drops        — sandbox WRITE scope
    data/runs/<job_id>/  work.duckdb, output.parquet, sample.csv, run.log

All runtime state under one root: `rm -rf data/*` is a clean demo reset, and the
sandbox policy in infra/openshell/policy.yaml is expressed against these same paths.

The autonomy dial (autonomy, retry_budget) is the one thing the UI can change at
runtime; it lives in the `default_settings` table, not here — §3.3. The paths above
are deliberately NOT settings: infra/openshell/policy.yaml grants the agent's sandbox
scopes against these same literal paths, so a UI-editable copy could point the watcher
somewhere the agent has no permission to read.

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
