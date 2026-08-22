#!/usr/bin/env bash
# One-command setup. Idempotent — safe to re-run, and re-running is the fix for most
# half-finished states. Same script on the laptop and on the GB10; PROFILE picks the
# inference route and whether the agent stack is expected to be present.
set -euo pipefail

cd "$(dirname "$0")/.."
PROFILE="${PROFILE:-$([ "$(uname -s)" = "Darwin" ] && echo mac || echo gb10)}"
echo "▶ bootstrap · profile=$PROFILE · $(uname -s)/$(uname -m)"

# ---------------------------------------------------------------- python backend
PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
  for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
fi

if [ ! -d .venv ]; then
  echo "▶ creating .venv"
  "$PYTHON_BIN" -m venv .venv
fi

# vendor/ holds pre-downloaded wheels (make vendor, run on the laptop before the
# event). Falls back to PyPI when it is absent or incomplete.
if [ -d vendor/wheels ]; then
  echo "▶ installing backend deps from vendor/wheels (offline)"
  .venv/bin/pip install --quiet --no-index --find-links vendor/wheels -r backend/requirements.txt
else
  echo "▶ installing backend deps from PyPI"
  .venv/bin/pip install --quiet -r backend/requirements.txt
fi

# --------------------------------------------------------------------- frontend
# A committed frontend/dist means the GB10 never waits on `npm install`.
if [ -d frontend/dist ] && [ "$PROFILE" = "gb10" ]; then
  echo "▶ using prebuilt frontend/dist (skipping npm)"
elif command -v npm >/dev/null 2>&1; then
  echo "▶ installing frontend deps"
  npm --prefix frontend install --silent
else
  echo "⚠ npm not found — frontend will not build. Backend-only run is still possible."
fi

# ------------------------------------------------------------------ app state
mkdir -p data/inbox data/runs data/samples data/proposals
if [ ! -f data/app.db ]; then
  echo "▶ creating data/app.db"
  .venv/bin/python scripts/init_db.py
  .venv/bin/python scripts/seed_demo.py
else
  echo "▶ data/app.db exists — leaving it alone (make reset to rebuild)"
fi

# --------------------------------------------------------------- agent stack
# The app runs without any of this in AUTOETL_AGENT_MODE=stub.
if ! command -v nemoclaw >/dev/null 2>&1; then
  echo "⚠ nemoclaw not on PATH — see infra/README.md."
  echo "  Node clash is the usual cause: NemoClaw wants 24, OpenShell wants 22."
  echo "  Fix: nvm alias default 24"
else
  case "$PROFILE" in
    gb10)
      echo "▶ GB10: bring up the sandbox with local Nemotron"
      echo "  run: nemoclaw setup-spark        # then re-run make check"
      ;;
    mac)
      echo "▶ mac: sandbox runs in the Docker Desktop VM; inference routes to Cloud NIM"
      echo "  (local Ollama inference is broken in the sandbox — NemoClaw#260)"
      ;;
  esac
fi

echo ""
echo "✅ bootstrap complete. Next: make check"
