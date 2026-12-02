#!/usr/bin/env bash
# 一键部署（Linux / macOS）：建 venv、装依赖、下载引擎、打补丁、装适配器、启动桥
#   bash deploy/setup.sh
#   bash deploy/setup.sh --engine ~/Tools/astrbot_plugin_douyin_dm --no-start
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PY_BIN="${PYTHON:-}"
if [ -z "$PY_BIN" ]; then
  for candidate in python3.12 python3.11 python3.10 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then PY_BIN="$candidate"; break; fi
  done
fi
if [ -z "$PY_BIN" ]; then
  echo "需要 Python 3.10+：请先安装 python3 后重试。" >&2
  exit 1
fi

echo "Using $PY_BIN ($("$PY_BIN" -V 2>&1))"
exec "$PY_BIN" "$ROOT/deploy/setup.py" "$@"
