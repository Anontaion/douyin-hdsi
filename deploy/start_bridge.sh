#!/usr/bin/env bash
# 启动抖音私信伴生桥（Linux / macOS）
#   bash deploy/start_bridge.sh
#   bash deploy/start_bridge.sh --no-open
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PY_BIN=""
for candidate in "$ROOT/.venv/bin/python" "$ROOT/runtime/python/bin/python3"; do
  if [ -x "$candidate" ]; then PY_BIN="$candidate"; break; fi
done
if [ -z "$PY_BIN" ]; then
  PY_BIN="$(command -v python3 || true)"
fi
if [ -z "$PY_BIN" ]; then
  echo "未初始化：请先运行 bash deploy/setup.sh" >&2
  exit 1
fi

exec "$PY_BIN" "$ROOT/deploy/run_bridge.py" "$@"
