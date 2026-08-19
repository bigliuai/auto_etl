#!/usr/bin/env bash
# Backend :8000 + frontend :3000 + DB studio :4000, killed together on Ctrl-C.
set -euo pipefail

cd "$(dirname "$0")/.."
PROFILE="${PROFILE:-$([ "$(uname -s)" = "Darwin" ] && echo mac || echo gb10)}"

# Profile env is a checked-in default; .env.local overrides it and is gitignored.
set -a
[ -f "env/$PROFILE.env" ] && . "env/$PROFILE.env"
[ -f .env.local ] && . .env.local
set +a

echo "▶ profile=$PROFILE  agent_mode=${AUTOETL_AGENT_MODE:-stub}"

BACKEND=""
STUDIO=""
FRONTEND=""

# npx runs the studio server as a child, so signalling only the npx wrapper leaves
# :4000 bound — kill each job's children first, then the job itself.
# Plain vars, not an array: macOS bash is 3.2, where "${A[@]}" on an empty array
# trips `set -u`.
cleanup() {
  trap - EXIT                       # cleanup is reachable twice (INT then EXIT)
  for p in $BACKEND $STUDIO $FRONTEND; do
    pkill -P "$p" 2>/dev/null || true
    kill "$p" 2>/dev/null || true
  done
}
trap cleanup EXIT INT TERM

.venv/bin/uvicorn backend.app.main:app --reload --port 8000 &
BACKEND=$!

# Browse data/app.db at :4000 — table editor, SQL, ER diagram.
#
# OFF on gb10 (env/gb10.env), and not just to save a port: the CLI serves a shell that
# iframes https://studio.outerbase.com/embed, so the UI needs network egress that
# profile does not have. It would not render there, and running it during the demo
# would undercut the "never leaves the device" claim.
STUDIO_PORT="${AUTOETL_STUDIO_PORT:-4000}"
if [ "${AUTOETL_STUDIO:-0}" = "1" ]; then
  npx -y @outerbase/studio "${AUTOETL_DATA_DIR:-./data}/app.db" \
      --port "$STUDIO_PORT" >data/studio.log 2>&1 &
  STUDIO=$!
  echo "▶ studio   http://localhost:$STUDIO_PORT  (log: data/studio.log)"
fi

# Vite is backgrounded and waited on rather than run in the foreground: a
# non-interactive shell defers traps until the foreground command returns, so a plain
# `kill` on this script would queue behind vite and never fire cleanup. `wait` is
# interruptible, so the trap runs immediately.
npm --prefix frontend run dev &
FRONTEND=$!

wait
