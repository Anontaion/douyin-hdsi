#!/usr/bin/env bash
# 环境诊断（Linux / macOS）
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "===== 基础环境 ====="
uname -a
command -v python3 && python3 -V
command -v node && node -v
command -v npm && npm -v
command -v ffmpeg && ffmpeg -version | head -1

echo
echo "===== 关键文件 ====="
[ -x "$ROOT/.venv/bin/python" ] && echo "[OK] .venv" || echo "[MISSING] .venv"
[ -f "$ROOT/deploy/paths.json" ] && echo "[OK] deploy/paths.json" || echo "[NOT YET] deploy/paths.json"
[ -f "$ROOT/bridge/koishi_bridge.py" ] && echo "[OK] bridge" || echo "[MISSING] bridge"

echo
echo "===== 桥依赖体检 ====="
if [ -x "$ROOT/.venv/bin/python" ]; then
  "$ROOT/.venv/bin/python" "$ROOT/deploy/run_bridge.py" --diagnose
else
  echo "Skipped: no .venv (run bash deploy/setup.sh first)"
fi
