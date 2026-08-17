#!/usr/bin/env bash
# Preflight — answers "can this machine run the demo right now?" with a list of
# pass/fail lines rather than a stack trace ten minutes into the presentation.
# Run it on the laptop after every setup change, and on the GB10 before going on stage.
set -uo pipefail

cd "$(dirname "$0")/.."
PROFILE="${PROFILE:-$([ "$(uname -s)" = "Darwin" ] && echo mac || echo gb10)}"
FAIL=0

ok()   { printf '  \033[32m✔\033[0m %s\n' "$1"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$1"; FAIL=1; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1"; }

echo "▶ preflight · profile=$PROFILE · $(uname -s)/$(uname -m)"
echo ""

echo "host"
[ -d .venv ] && ok ".venv present" || bad ".venv missing — run make setup"
.venv/bin/python -c 'import fastapi, duckdb, watchdog, pydantic' 2>/dev/null \
  && ok "backend deps import" || bad "backend deps missing — run make setup"
if command -v node >/dev/null; then
  NODE_MAJOR=$(node -v | sed 's/v\([0-9]*\).*/\1/')
  # NemoClaw targets 24, OpenShell targets 22. Newer is not safer here.
  if [ "$NODE_MAJOR" -ge 22 ] && [ "$NODE_MAJOR" -le 24 ]; then
    ok "node $(node -v)"
  else
    warn "node $(node -v) — NemoClaw wants 24, OpenShell 22. nvm alias default 24"
  fi
else
  warn "node not found (needed for OpenClaw)"
fi
for p in 8000 3000; do
  lsof -iTCP:$p -sTCP:LISTEN >/dev/null 2>&1 \
    && warn "port $p already in use" || ok "port $p free"
done

echo ""
echo "state"
[ -f data/app.db ] && ok "data/app.db exists" || bad "no database — run make setup"
DIRS_OK=1
for d in inbox runs samples proposals; do
  [ -w "data/$d" ] || { bad "data/$d not writable"; DIRS_OK=0; }
done
[ $DIRS_OK -eq 1 ] && ok "data/ writable"
NFIX=$(ls fixtures/demo 2>/dev/null | grep -vc '^README' || true)
[ "${NFIX:-0}" -ge 3 ] \
  && ok "demo fixtures present ($NFIX files)" \
  || bad "need 3 demo files in fixtures/demo, found ${NFIX:-0} — see §6"

echo ""
echo "agent stack"
if command -v nemoclaw >/dev/null 2>&1; then
  ok "nemoclaw on PATH"
  command -v openshell >/dev/null && ok "openshell on PATH" || warn "openshell not on PATH"
  docker info >/dev/null 2>&1 && ok "docker reachable" || bad "docker not running"
else
  warn "nemoclaw absent — only AUTOETL_AGENT_MODE=stub will work"
fi

if [ "$PROFILE" = "gb10" ]; then
  command -v nvidia-smi >/dev/null 2>&1 \
    && ok "GPU: $(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1)" \
    || bad "nvidia-smi missing — local Nemotron will not serve"
else
  warn "mac profile: inference routes to Cloud NIM, not local Nemotron"
  warn "the 'never leaves the device' claim is only true on the GB10"
fi

echo ""
if [ $FAIL -eq 0 ]; then
  echo "✅ preflight passed. Now prove it end to end: make demo"
else
  echo "❌ preflight failed — fix the ✗ lines above."
  exit 1
fi
