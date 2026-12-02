#!/usr/bin/env python3
"""Start the bridge with paths recorded by deploy/setup.py.

Keeps start scripts free of hardcoded Windows drive or /home paths:
the setup script writes deploy/paths.json, this launcher reads it.

    python deploy/run_bridge.py                # start, open setup page
    python deploy/run_bridge.py --no-open      # start without opening a browser
    python deploy/run_bridge.py --port 9000    # override port
    python deploy/run_bridge.py --engine /x --data-dir /y -- <extra bridge args>
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATHS_FILE = ROOT / "deploy" / "paths.json"
BRIDGE = ROOT / "bridge" / "koishi_bridge.py"


def load_paths() -> dict:
    if not PATHS_FILE.is_file():
        return {}
    try:
        return json.loads(PATHS_FILE.read_text("utf-8"))
    except Exception:
        return {}


def project_python() -> Path:
    if os.name == "nt":
        for candidate in (ROOT / "runtime" / "python" / "python.exe", ROOT / ".venv" / "Scripts" / "python.exe"):
            if candidate.is_file():
                return candidate
    else:
        for candidate in (ROOT / ".venv" / "bin" / "python", ROOT / "runtime" / "python" / "bin" / "python3"):
            if candidate.is_file():
                return candidate
    return Path(sys.executable)


def main() -> int:
    stored = load_paths()
    engine_default = stored.get("engine") or (
        r"D:\Tools\astrbot_plugin_douyin_dm" if os.name == "nt"
        else str(Path.home() / "Tools" / "astrbot_plugin_douyin_dm")
    )
    data_default = stored.get("dataDir") or (
        r"D:\Tools\douyin-data" if os.name == "nt" else str(Path.home() / "Tools" / "douyin-data")
    )

    parser = argparse.ArgumentParser(description="启动抖音私信伴生桥")
    parser.add_argument("--engine", default=engine_default)
    parser.add_argument("--data-dir", default=data_default)
    parser.add_argument("--port", type=int, default=int(stored.get("port") or 8788))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--no-open", action="store_true", help="启动后不打开设置页")
    parser.add_argument("--diagnose", action="store_true", help="只打印依赖体检结果")
    parser.add_argument("--extra", nargs=argparse.REMAINDER, default=[])
    args = parser.parse_args()

    if not BRIDGE.is_file():
        print("找不到 bridge/koishi_bridge.py，压缩包不完整。", file=sys.stderr)
        return 1

    command = [str(project_python()), str(BRIDGE),
               "--engine", args.engine, "--data-dir", args.data_dir,
               "--port", str(args.port), "--host", args.host]
    if not args.no_open:
        command.append("--setup")
    if args.diagnose:
        command.append("--diagnose")
    if os.name != "nt":
        # Linux / macOS: keep logs on disk so a crashed terminal still has traces.
        data_dir = Path(args.data_dir).expanduser()
        data_dir.mkdir(parents=True, exist_ok=True)
        with (data_dir / "bridge.log").open("ab") as logfile:
            return subprocess.call(command, cwd=str(ROOT), stdout=logfile, stderr=logfile)
    return subprocess.call(command, cwd=str(ROOT))


if __name__ == "__main__":
    raise SystemExit(main())
