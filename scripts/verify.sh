#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cloud=false
amap=false
preview=false

for option in "$@"; do
  case "$option" in
    --cloud) cloud=true ;;
    --amap) amap=true ;;
    --preview) preview=true ;;
    -h|--help)
      printf '%s\n' '用法：bash scripts/verify.sh [--cloud] [--amap] [--preview]' \
        '默认运行离线回归。--cloud 和 --amap 会调用已配置的真实服务。' \
        '--preview 只读检查当前 8186，默认不会启动或重启服务。'
      exit 0
      ;;
    *) echo "未知参数：$option" >&2; exit 2 ;;
  esac
done

failed=0
run() {
  local title="$1"
  shift
  printf '\n%s\n' "$title"
  if "$@"; then
    printf '通过 · %s\n' "$title"
  else
    printf '未通过 · %s\n' "$title" >&2
    failed=1
  fi
}

backend() (
  cd "$ROOT/backend"
  .venv/bin/python "$@"
)

frontend() (
  cd "$ROOT/frontend"
  npx --no-install tsc --noEmit && npm run lint && npm test && npm run build
)

run '后端 pytest（含自然口语 API 回归）' backend -m pytest
run '36 条 Mock 对抗基准' backend tests/eval_v2_benchmark.py --mode mock
run '前端类型检查、Lint、单测与构建' frontend
run '隔离端口重启及 SQLite 持久化' bash "$ROOT/scripts/restart-check.sh"

if "$cloud"; then
  run '真实 DeepSeek 规划、自然口语与未缓存播报' backend ../scripts/check_integrations.py cloud
  run '36 条 Cloud 对抗基准' backend tests/eval_v2_benchmark.py --mode cloud
fi
if "$amap"; then
  run '真实高德算路、POI 与天气' backend ../scripts/check_integrations.py amap
fi
if "$preview"; then
  run '当前 8186 进程、构建与只读接口' backend ../scripts/check_integrations.py preview
fi

exit "$failed"
