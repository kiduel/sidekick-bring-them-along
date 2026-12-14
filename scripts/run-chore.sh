#!/usr/bin/env bash
# Run one live chore trial: SmolVM sandbox + Notte browser + TraceRoot trace.
# Usage: scripts/run-chore.sh [agent] [model]     (default: codex openai/gpt-5.4-mini)
# Needs scripts/world-up.sh to have been run first.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WS="$(dirname "$ROOT")"
RUN="$ROOT/.run"
export PATH="$HOME/.local/bin:$PATH"
set -a; . "$WS/.env"; . "$RUN/env"; set +a
[ -n "${ANTHROPIC_API_KEY:-}" ] || unset ANTHROPIC_API_KEY
[ -n "${SMOL_CLOUD_TOKEN:-}" ] || unset SMOL_CLOUD_TOKEN
AGENT="${1:-codex}"; MODEL="${2:-openai/gpt-5.4-mini}"
curl -fsS -X POST "$BAYLINE_BASE_URL/__reset" >/dev/null   # fresh world state for every run
cd "$ROOT"
export PYTHONPATH="$ROOT:$WS/personal-agent-bench${PYTHONPATH:+:$PYTHONPATH}"
harbor run -p "$RUN/task" -e smol -a "$AGENT" -m "$MODEL" --plugin traceroot -o "$ROOT/jobs" -y
echo "grade: $(curl -fsS "$BAYLINE_BASE_URL/__grade" | head -c 600)"
