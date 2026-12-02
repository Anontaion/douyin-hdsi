#!/usr/bin/env python3
"""One-click setup for douyin-hdsi on Windows, without PowerShell.

Why Python: Windows Defender and some endpoint tools block
`powershell -ExecutionPolicy Bypass` one-liners. This script does the same
work with the bundled Python: install bridge deps, download the engine if
needed, patch the engine for nested comment replies, install the Koishi
adapter (remove old copy first), then start the bridge.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = "koishi-plugin-adapter-douyin-dm"


def log(message: str) -> None:
    print(message, flush=True)


def bundled_python() -> Path:
    candidates = [ROOT / "runtime" / "python" / "python.exe", ROOT / ".venv" / "Scripts" / "python.exe"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def run(command: list[str], cwd: Path | None = None, check: bool = False) -> int:
    log("> " + " ".join(str(item) for item in command))
    try:
        completed = subprocess.run(command, cwd=str(cwd) if cwd else None)
    except FileNotFoundError:
        log("Command not found: " + command[0])
        return 127
    if check and completed.returncode != 0:
        raise SystemExit("Command failed with exit code %d" % completed.returncode)
    return completed.returncode


def install_bridge_deps(python: Path) -> None:
    requirements = ROOT / "bridge" / "requirements.txt"
    wheels = ROOT / "vendor" / "wheels"
    if wheels.is_dir():
        code = run([str(python), "-m", "pip", "install", "--no-index", "--find-links", str(wheels),
                    "--disable-pip-version-check", "-r", str(requirements)])
    else:
        code = run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(requirements)])
    if code != 0:
        raise SystemExit("Python dependency install failed. Re-download the full package.")


def ensure_engine(engine: Path) -> None:
    if (engine / "mimi_douyin").is_dir():
        return
    if engine.exists() and any(engine.iterdir()):
        raise SystemExit("Engine directory exists but has no mimi_douyin: %s" % engine)
    if engine.exists():
        shutil.rmtree(engine, ignore_errors=True)
    urls = [
        "https://ghproxy.net/https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm/archive/refs/heads/main.zip",
        "https://gh-proxy.com/https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm/archive/refs/heads/main.zip",
    ]
    archive = Path(tempfile.gettempdir()) / "astrbot_plugin_douyin_dm-main.zip"
    downloaded = False
    for url in urls:
        try:
            log("Downloading engine: " + url)
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 douyin-hdsi-setup"})
            with urllib.request.urlopen(request, timeout=180) as response, archive.open("wb") as target:
                shutil.copyfileobj(response, target)
            if archive.stat().st_size >= 100000:
                downloaded = True
                break
        except Exception as exc:
            log("Mirror failed: %s" % exc)
    if not downloaded:
        raise SystemExit("Engine download failed. Download the upstream ZIP manually and extract it to %s" % engine)
    with tempfile.TemporaryDirectory(prefix="douyin-engine-") as temporary:
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(temporary)
        roots = [item for item in Path(temporary).iterdir() if item.is_dir()]
        source = next((item for item in roots if (item / "mimi_douyin").is_dir()), None)
        if source is None:
            raise SystemExit("The engine ZIP has no mimi_douyin directory.")
        engine.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(engine))
    log("Engine ready: %s" % engine)


def patch_engine(engine: Path) -> None:
    sys.path.insert(0, str(ROOT / "bridge"))
    try:
        from engine_patch.patch import patch_engine as patch
        state = patch(engine)
        if state == "engine-patch-applied":
            log("引擎补丁已应用（嵌套回复/博主主页）。")
        elif str(state).startswith("engine-patch-skipped"):
            log("引擎补丁未应用：已启动，但嵌套回复/博主主页监控暂不可用。")
    except Exception as exc:
        log("引擎补丁未加载（不影响启动）：%s" % exc)


def find_yarn(instance: Path) -> Path | None:
    releases = instance / ".yarn" / "releases"
    if not releases.is_dir():
        return None
    items = sorted(releases.glob("yarn-*.cjs"))
    return items[-1] if items else None


def install_adapter(instance: Path) -> None:
    tgz = ROOT / "release" / "koishi-plugin-adapter-douyin-dm-0.1.5.tgz"
    if not tgz.is_file():
        raise SystemExit("Adapter package missing: %s" % tgz)
    if not instance.is_dir():
        log("Koishi instance not found; skip adapter install: %s" % instance)
        return
    yarn = find_yarn(instance)
    if not yarn:
        log("Koishi yarn not found; skip adapter install.")
        return
    node = shutil.which("node")
    if not node:
        log("Node not found in PATH; skip adapter install.")
        return
    config = instance / "koishi.yml"
    config_backup = None
    if config.is_file():
        config_backup = config.read_bytes()
    # Yarn 4 replaces a package with the same name, but removing the old copy
    # first avoids duplicate file: entries and stale 0.1.3 versions.
    run([node, str(yarn), "remove", PKG], cwd=instance)
    target = PKG + "@file:" + str(tgz).replace("\\", "/")
    code = run([node, str(yarn), "add", target, "--exact"], cwd=instance)
    if code != 0:
        log("Adapter install failed. Manual command:")
        log('node "%s" add "%s" --exact' % (yarn, target))
        return
    # Package operations must not rewrite Koishi's plugin config. If they did,
    # restore the byte-identical koishi.yml captured before the install.
    if config_backup is not None and config.is_file() and config.read_bytes() != config_backup:
        config.write_bytes(config_backup)
        log("Restored koishi.yml (adapter install had changed it).")
    log("Adapter 0.1.5 installed; existing plugin config preserved.")


def start_bridge(python: Path, engine: Path, data: Path, port: int) -> None:
    command = [str(python), str(ROOT / "bridge" / "koishi_bridge.py"),
               "--engine", str(engine), "--data-dir", str(data), "--port", str(port), "--setup"]
    log("Starting bridge...")
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen(command, cwd=str(ROOT), creationflags=flags)
    time.sleep(1.5)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", default=r"D:\Tools\astrbot_plugin_douyin_dm")
    parser.add_argument("--data-dir", default=r"D:\Tools\douyin-data")
    parser.add_argument("--instance", default=str(Path(os.environ.get("APPDATA", "")) / "Koishi" / "Desktop" / "data" / "instances" / "default"))
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--no-adapter", action="store_true")
    parser.add_argument("--no-start", action="store_true")
    args = parser.parse_args()
    os.chdir(ROOT)
    python = bundled_python()
    log("Using Python: %s" % python)
    install_bridge_deps(python)
    ensure_engine(Path(args.engine))
    patch_engine(Path(args.engine))
    # Install/check Playwright + browser + ffmpeg using the upstream probe.
    log("Checking browser dependencies...")
    dep_code = run([str(python), str(ROOT / "bridge" / "koishi_bridge.py"),
                    "--engine", args.engine, "--data-dir", args.data_dir, "--install-deps"])
    if dep_code != 0:
        log("Browser dependency check failed; the bridge will retry when started.")
    if not args.no_adapter:
        install_adapter(Path(args.instance))
    if not args.no_start:
        start_bridge(python, Path(args.engine), Path(args.data_dir), args.port)
    log("Done. If the browser did not open, visit http://127.0.0.1:%d/setup" % args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
