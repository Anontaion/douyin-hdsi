#!/usr/bin/env bash
# 兼容旧入口：转调 deploy/setup.py（推荐直接用 deploy/setup.sh）
#   bash deploy/setup_macos_linux.sh [engine] [data]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENGINE="${1:-}"
DATA="${2:-}"
if [ -n "$ENGINE" ] && [ -n "$DATA" ]; then
  exec bash "$ROOT/deploy/setup.sh" --engine "$ENGINE" --data-dir "$DATA"
elif [ -n "$ENGINE" ]; then
  exec bash "$ROOT/deploy/setup.sh" --engine "$ENGINE"
else
  exec bash "$ROOT/deploy/setup.sh"
fi
