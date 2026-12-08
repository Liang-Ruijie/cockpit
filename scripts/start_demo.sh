#!/usr/bin/env bash
# 以前台单进程启动独立演示库。若端口已有运行者，直接退出。
set -e
BACKEND="$(cd "$(dirname "$0")/../backend" && pwd)"
cd "$BACKEND"
PREVIEW_PORT="${PORT:-8000}"
export DATA_DIR="${COCKPIT_DEMO_DATA_DIR:-$BACKEND/data/demo}"
export DATABASE_URL="${COCKPIT_DEMO_DB_PATH:-$DATA_DIR/cockpit.db}"

.venv/bin/python - "$PREVIEW_PORT" <<'PY_GUARD'
import socket
import sys

try:
    port = int(sys.argv[1])
    if not 1 <= port <= 65535:
        raise ValueError
except ValueError:
    sys.exit("PORT 必须是 1 到 65535 之间的整数。")
try:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port))
except OSError:
    sys.exit(f"端口 {port} 无法绑定。先核对当前监听和启动任务，避免重复启动预览。")
PY_GUARD
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$PREVIEW_PORT"
