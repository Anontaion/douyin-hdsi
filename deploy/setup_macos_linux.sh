#!/usr/bin/env bash
# 用法：
#   bash deploy/setup_macos_linux.sh /path/to/astrbot_plugin_douyin_dm /path/to/douyin-data
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENGINE="${1:-$HOME/Tools/astrbot_plugin_douyin_dm}"
DATA="${2:-$HOME/Tools/douyin-data}"

command -v python3 >/dev/null || { echo "需要 Python 3.10+"; exit 1; }
[ -d "$ENGINE" ] || { echo "找不到引擎目录：$ENGINE"; exit 1; }

cd "$ROOT"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r bridge/requirements.txt
.venv/bin/python bridge/koishi_bridge.py --engine "$ENGINE" --data-dir "$DATA" --install-deps

echo
echo "完成。启动桥："
echo "  .venv/bin/python bridge/koishi_bridge.py --engine '$ENGINE' --data-dir '$DATA'"
