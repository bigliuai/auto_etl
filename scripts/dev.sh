#!/usr/bin/env bash
# Backend :8000 + frontend :3000, both in the foreground, killed together on Ctrl-C.
set -euo pipefail

cd "$(dirname "$0")/.."
PROFILE="${PROFILE:-$([ "$(uname -s)" = "Darwin" ] && echo mac || echo gb10)}"

# Profile env is a checked-in default; .env.local overrides it and is gitignored.
set -a
[ -f "env/$PROFILE.env" ] && . "env/$PROFILE.env"
[ -f .env.local ] && . .env.local
set +a

echo "▶ profile=$PROFILE  agent_mode=${AUTOETL_AGENT_MODE:-stub}"

.venv/bin/uvicorn backend.app.main:app --reload --port 8000 &
BACKEND=$!
trap 'kill $BACKEND 2>/dev/null' EXIT

npm --prefix frontend run dev
