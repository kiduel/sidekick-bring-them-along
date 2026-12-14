#!/usr/bin/env bash
# Start everything a realistic chore run needs, in the background:
#   simulated world (Bayline) -> public tunnel -> Notte cloud browser -> Playwright MCP bridge -> public tunnel
# then render a Harbor task folder that points at them.
# Usage: scripts/world-up.sh [task-id]      (default: pay-rent)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WS="$(dirname "$ROOT")"
TASK="${1:-pay-rent}"
RUN="$ROOT/.run"
EX="$WS/traceroot-harbor/examples/bayline-pay-rent"
BENCH="$WS/personal-agent-bench"
export PATH="$HOME/.local/bin:$PATH"
set -a; . "$WS/.env"; set +a

"$ROOT/scripts/world-down.sh" >/dev/null 2>&1 || true
mkdir -p "$RUN"

wait_url() {  # wait_url <logfile> -> prints the trycloudflare URL
  for _ in $(seq 1 60); do
    u="$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$1" 2>/dev/null | head -1 || true)"
    [ -n "$u" ] && { echo "$u"; return 0; }
    sleep 1
  done
  echo "tunnel did not come up; see $1" >&2; return 1
}

# 1. Tunnel for the world, then the world proxy (it needs to know its public URL).
nohup cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8788 >"$RUN/tunnel-world.log" 2>&1 &
echo $! >"$RUN/tunnel-world.pid"
BAYLINE_BASE_URL="$(wait_url "$RUN/tunnel-world.log")"
nohup "$BENCH/.venv/bin/python" "$EX/hosted_world_proxy.py" --bench-dir "$BENCH" --task "$TASK" \
  --port 8788 --public-base "$BAYLINE_BASE_URL" >"$RUN/world.log" 2>&1 &
echo $! >"$RUN/world.pid"

# 2. Notte cloud browser session (prints nothing secret; details go to .run/notte.json).
uv run --no-project --python 3.12 --with notte-sdk python - "$RUN/notte.json" <<'PY'
import json, os, pathlib, sys
from notte_sdk import NotteClient
c = NotteClient(api_key=os.environ["NOTTE_API_KEY"])
s = c.sessions.start(headless=True)
d = c.sessions.debug_info(session_id=s.session_id)
p = pathlib.Path(sys.argv[1])
p.write_text(json.dumps({"session_id": s.session_id, "cdp_url": d.ws.cdp, "viewer_url": d.debug_url}))
p.chmod(0o600)
PY
NOTTE_SESSION_ID="$(jq -r .session_id "$RUN/notte.json")"
NOTTE_VIEWER_URL="$(jq -r .viewer_url "$RUN/notte.json")"

# 3. Playwright MCP bridge onto that browser, and its tunnel.
nohup npx -y @playwright/mcp@0.0.68 --cdp-endpoint "$(jq -r .cdp_url "$RUN/notte.json")" \
  --host 127.0.0.1 --port 8939 --allowed-hosts '*' --output-mode stdout >"$RUN/bridge.log" 2>&1 &
echo $! >"$RUN/bridge.pid"
nohup cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8939 >"$RUN/tunnel-bridge.log" 2>&1 &
echo $! >"$RUN/tunnel-bridge.pid"
BROWSER_MCP_URL="$(wait_url "$RUN/tunnel-bridge.log")/mcp"

# 4. Wait for the world to answer through the tunnel, then render the Harbor task.
for _ in $(seq 1 60); do curl -fsS "$BAYLINE_BASE_URL/__health" >/dev/null 2>&1 && break; sleep 2; done
curl -fsS "$BAYLINE_BASE_URL/__health" >/dev/null || { echo "world not reachable at $BAYLINE_BASE_URL; see $RUN/world.log" >&2; exit 1; }
python3 "$EX/render.py" --bayline-url "$BAYLINE_BASE_URL" --browser-mcp-url "$BROWSER_MCP_URL" \
  --notte-session-id "$NOTTE_SESSION_ID" --notte-viewer-url "$NOTTE_VIEWER_URL" --out "$RUN/task" >/dev/null

cat >"$RUN/env" <<ENV
BAYLINE_BASE_URL=$BAYLINE_BASE_URL
BROWSER_MCP_URL=$BROWSER_MCP_URL
NOTTE_SESSION_ID=$NOTTE_SESSION_ID
NOTTE_VIEWER_URL=$NOTTE_VIEWER_URL
TASK=$TASK
ENV
echo "world:        $BAYLINE_BASE_URL"
echo "live viewer:  $NOTTE_VIEWER_URL"
echo "task folder:  $RUN/task"
