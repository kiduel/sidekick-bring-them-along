#!/usr/bin/env bash
# Stop everything world-up.sh started and end the Notte session (stops billing).
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WS="$(dirname "$ROOT")"
RUN="$ROOT/.run"
set -a; . "$WS/.env"; set +a
for f in "$RUN"/*.pid; do
  [ -f "$f" ] || continue
  pid="$(cat "$f")"; pkill -P "$pid" 2>/dev/null; kill "$pid" 2>/dev/null; rm -f "$f"
done
if [ -f "$RUN/notte.json" ]; then
  SID="$(jq -r .session_id "$RUN/notte.json")" uv run --no-project --python 3.12 --with notte-sdk python -c '
import os
from notte_sdk import NotteClient
NotteClient(api_key=os.environ["NOTTE_API_KEY"]).sessions.stop(session_id=os.environ["SID"])' >/dev/null 2>&1
  rm -f "$RUN/notte.json"
fi
echo "stopped"
