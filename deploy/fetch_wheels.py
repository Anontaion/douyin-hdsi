#!/usr/bin/env python3
"""下载 Windows x64 / Python 3.12 的离线 wheel，供 deploy/setup.py 离线安装。

用法：
    python deploy/fetch_wheels.py
    python deploy/fetch_wheels.py --python-version 311 --platform win_amd64
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WHEELS = ROOT / "vendor" / "wheels"


def main() -> int:
    ap = argparse.ArgumentParser(description="Download offline wheels for the bridge")
    ap.add_argument("--platform", default="win_amd64", help="pip --platform, 默认 win_amd64")
    ap.add_argument("--python-version", default="312", help="pip --python-version, 默认 312")
    args = ap.parse_args()

    WHEELS.mkdir(parents=True, exist_ok=True)
    requirements = ROOT / "bridge" / "requirements.txt"
    if not requirements.is_file():
        print("找不到 %s" % requirements, file=sys.stderr)
        return 1

    command = [
        sys.executable, "-m", "pip", "download",
        "-r", str(requirements),
        "--only-binary=:all:",
        "--platform", args.platform,
        "--python-version", args.python_version,
        "--implementation", "cp",
        "-d", str(WHEELS),
    ]
    print("> " + " ".join(command))
    code = subprocess.call(command)
    if code == 0:
        print("\n完成：%s" % WHEELS)
        print("现在 deploy/setup.py 会优先离线安装。")
    else:
        print("\n下载失败，请检查网络或 pip 版本（建议 pip >= 23）。", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
