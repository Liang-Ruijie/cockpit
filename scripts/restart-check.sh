#!/usr/bin/env bash
# Verify that a V2 run and state survive a process restart.
set -euo pipefail

BACKEND="$(cd "$(dirname "$0")/../backend" && pwd)"
PORT="${RESTART_CHECK_PORT:-8123}"
URL="http://127.0.0.1:$PORT"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/cockpit-restart.XXXXXX")"
export MODEL_PROVIDER=mock MODEL_API_KEY="" AMAP_WEB_KEY="" AMAP_JS_KEY="" AMAP_JS_SECRET="" TTS_WARMUP=0 TTS_CACHE_DIR=""
export DATABASE_URL="$WORK/cockpit.db" DATA_DIR="$WORK"
PID=""
stop() {
  if [ -n "$PID" ]; then
    kill "$PID" 2>/dev/null || true
    wait "$PID" 2>/dev/null || true
    PID=""
  fi
}
cleanup() { stop; rm -rf "$WORK"; }
trap cleanup EXIT

cd "$BACKEND"
if curl -s --max-time 1 "$URL/api/v2/state" >/dev/null; then
  echo "端口 $PORT 已被占用，请设置 RESTART_CHECK_PORT。" >&2
  exit 1
fi

start() {
  .venv/bin/python -m uvicorn app.main:app --port "$PORT" >"$WORK/server.log" 2>&1 &
  PID=$!
  for _ in $(seq 1 50); do
    if ! kill -0 "$PID" 2>/dev/null; then break; fi
    if curl -fsS --max-time 1 "$URL/api/v2/state" >/dev/null 2>&1; then return; fi
    sleep 0.1
  done
  cat "$WORK/server.log" >&2
  return 1
}

start
curl -fsS "$URL/api/v2/runs" -H 'Content-Type: application/json' \
  -d '{"user_input":"空调调到24度"}' >"$WORK/before.json"
RUN_ID="$(.venv/bin/python -c 'import json,sys; record=json.load(sys.stdin); assert record["tasks"][0]["status"] == "success"; print(record["run_id"])' <"$WORK/before.json")"
curl -fsS "$URL/api/v2/state" >"$WORK/before-state.json"
stop
start
curl -fsS "$URL/api/v2/runs/$RUN_ID" >"$WORK/after.json"
curl -fsS "$URL/api/v2/state" >"$WORK/state.json"
.venv/bin/python - "$WORK" <<'PY'
import json
from pathlib import Path
import sys

directory = Path(sys.argv[1])
before, after, state_before, state_after = [
    json.loads((directory / name).read_text())
    for name in ("before.json", "after.json", "before-state.json", "state.json")
]
assert before == after
assert state_before == state_after
assert state_after["vehicle"]["climate"]["driver"] == 24
PY
echo "通过：V2 运行记录和模拟车况在重启后可恢复。"
