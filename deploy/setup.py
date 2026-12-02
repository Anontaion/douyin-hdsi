#!/usr/bin/env python3
"""One-click setup for douyin-hdsi on Windows / Linux / macOS.

Why Python instead of PowerShell: Windows Defender and some endpoint tools
block `powershell -ExecutionPolicy Bypass` one-liners. This script does the
same work with a plain interpreter:

  1. prepare a Python environment (bundled runtime on Windows, .venv elsewhere);
  2. install bridge dependencies (offline wheels when they match this platform);
  3. download the upstream engine when missing and patch it;
  4. install / overwrite the Koishi adapter, keeping koishi.yml untouched;
  5. write deploy/paths.json so start scripts never hardcode paths;
  6. start the bridge and print the setup page URL.

Examples:
    python deploy/setup.py
    python deploy/setup.py --engine ~/Tools/astrbot_plugin_douyin_dm --no-start
"""
from __future__ import annotations

import argparse
import json
import os
import platform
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
PATHS_FILE = ROOT / "deploy" / "paths.json"


def log(message: str) -> None:
    print(message, flush=True)


def is_windows() -> bool:
    return os.name == "nt"


def default_engine() -> Path:
    if is_windows():
        return Path(r"D:\Tools\astrbot_plugin_douyin_dm")
    return Path.home() / "Tools" / "astrbot_plugin_douyin_dm"


def default_data() -> Path:
    if is_windows():
        return Path(r"D:\Tools\douyin-data")
    return Path.home() / "Tools" / "douyin-data"


def default_instance() -> Path:
    """Best-effort Koishi instance directory."""
    if is_windows():
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "Koishi" / "Desktop" / "data" / "instances" / "default"
    for candidate in (
        Path.home() / "koishi",
        Path.home() / ".koishi",
        Path.home() / "Koishi",
        ROOT.parent / "koishi",
        Path.cwd() / "koishi",
    ):
        if (candidate / "koishi.yml").is_file() or (candidate / "package.json").is_file():
            return candidate
    return Path.home() / "koishi"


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


def py_ok(path: Path) -> bool:
    return path.is_file() if is_windows() else os.access(path, os.X_OK)


def bundled_python() -> Path:
    if is_windows():
        for candidate in (ROOT / "runtime" / "python" / "python.exe", ROOT / ".venv" / "Scripts" / "python.exe"):
            if candidate.is_file():
                return candidate
    else:
        for candidate in (ROOT / ".venv" / "bin" / "python", ROOT / "runtime" / "python" / "bin" / "python3"):
            if py_ok(candidate):
                return candidate
    return Path(sys.executable)


def ensure_venv() -> Path:
    """Create a project-local venv when running on a bare system Python."""
    venv = ROOT / ".venv"
    marker = venv / ("Scripts/python.exe" if is_windows() else "bin/python")
    if py_ok(marker):
        return marker
    log("Creating virtual environment at %s" % venv)
    code = run([sys.executable, "-m", "venv", str(venv)])
    if code != 0 or not py_ok(marker):
        log("venv creation failed; falling back to %s" % sys.executable)
        return Path(sys.executable)
    return marker


def wheels_for_this_platform() -> Path | None:
    """vendor/wheels only holds win_amd64 / cp312 wheels by default."""
    wheels = ROOT / "vendor" / "wheels"
    if not wheels.is_dir() or not any(wheels.glob("*.whl")):
        return None
    tag = "cp%d%d" % (sys.version_info.major, sys.version_info.minor)
    names = [item.name for item in wheels.glob("*.whl")]
    if is_windows():
        return wheels if any("win_amd64" in name for name in names) else None
    machine = platform.machine().lower()
    if platform.system() == "Darwin":
        return wheels if any("macosx" in name for name in names) else None
    if machine in ("x86_64", "amd64"):
        return wheels if any("manylinux" in name and tag in name for name in names) else None
    return None


def install_bridge_deps(python: Path) -> None:
    requirements = ROOT / "bridge" / "requirements.txt"
    if not requirements.is_file():
        raise SystemExit("bridge/requirements.txt 缺失，压缩包不完整。")
    run([str(python), "-m", "pip", "install", "--upgrade", "pip", "--disable-pip-version-check", "--quiet"])
    wheels = wheels_for_this_platform()
    if wheels is not None:
        log("离线 wheel：%s" % wheels)
        code = run([str(python), "-m", "pip", "install", "--no-index", "--find-links", str(wheels),
                    "--disable-pip-version-check", "-r", str(requirements)])
        if code == 0:
            return
        log("离线安装失败，改用在线安装。")
    code = run([str(python), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(requirements)])
    if code != 0:
        raise SystemExit("Python 依赖安装失败，请检查网络 / pip 后重跑。")


def ensure_engine(engine: Path) -> None:
    if (engine / "mimi_douyin").is_dir():
        return
    if engine.exists() and any(engine.iterdir()):
        raise SystemExit("引擎目录存在但没有 mimi_douyin：%s" % engine)
    if engine.exists():
        shutil.rmtree(engine, ignore_errors=True)
    urls = [
        "https://codeload.github.com/lxy005tt-collab/astrbot_plugin_douyin_dm/zip/refs/heads/main",
        "https://ghproxy.net/https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm/archive/refs/heads/main.zip",
        "https://gh-proxy.com/https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm/archive/refs/heads/main.zip",
    ]
    archive = Path(tempfile.gettempdir()) / "astrbot_plugin_douyin_dm-main.zip"
    downloaded = False
    for url in urls:
        try:
            log("下载引擎：" + url)
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 douyin-hdsi-setup"})
            with urllib.request.urlopen(request, timeout=180) as response, archive.open("wb") as target:
                shutil.copyfileobj(response, target)
            if archive.stat().st_size >= 100000:
                downloaded = True
                break
        except Exception as exc:
            log("镜像失败：%s" % exc)
    if not downloaded:
        raise SystemExit("引擎下载失败。请手动 clone https://github.com/lxy005tt-collab/astrbot_plugin_douyin_dm 到 %s 后重跑。" % engine)
    with tempfile.TemporaryDirectory(prefix="douyin-engine-") as temporary:
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(temporary)
        roots = [item for item in Path(temporary).iterdir() if item.is_dir()]
        source = next((item for item in roots if (item / "mimi_douyin").is_dir()), None)
        if source is None:
            raise SystemExit("引擎压缩包里没有 mimi_douyin 目录。")
        engine.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(engine))
    log("引擎就绪：%s" % engine)


def patch_engine(engine: Path) -> None:
    sys.path.insert(0, str(ROOT / "bridge"))
    try:
        from engine_patch.patch import patch_engine as patch
        state = patch(engine)
        if state == "engine-patch-applied":
            log("引擎补丁已应用（嵌套回复 / 博主主页 / 低内存浏览器）。")
        elif state == "engine-patch-already":
            log("引擎补丁已是最新。")
        elif str(state).startswith("engine-patch-skipped"):
            log("引擎补丁未应用：%s（桥仍可启动，相关功能不可用）" % str(state).split(":", 1)[-1].strip())
    except Exception as exc:
        log("引擎补丁未加载（不影响启动）：%s" % exc)


def version_key(path: Path) -> tuple:
    stem = path.name[len(PKG) + 1: -4]
    parts = [int(chunk) if chunk.isdigit() else 0 for chunk in stem.split(".")]
    return tuple(parts)


def latest_adapter_tgz() -> Path | None:
    release = ROOT / "release"
    if not release.is_dir():
        return None
    items = [item for item in release.glob("%s-*.tgz" % PKG) if item.is_file()]
    return sorted(items, key=version_key)[-1] if items else None


def find_node() -> str | None:
    node = shutil.which("node")
    if node:
        return node
    candidates = (
        (Path(r"D:\nodes\node.exe"), Path(r"C:\Program Files\nodejs\node.exe")) if is_windows()
        else (Path("/usr/local/bin/node"), Path("/usr/bin/node"), Path.home() / ".nvm/current/bin/node")
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def find_yarn(instance: Path) -> Path | None:
    releases = instance / ".yarn" / "releases"
    if not releases.is_dir():
        return None
    items = sorted(releases.glob("yarn-*.cjs"))
    return items[-1] if items else None


def yarn_add(instance: Path, node: str, yarn: Path, tgz: Path) -> int:
    run([node, str(yarn), "remove", PKG], cwd=instance)
    target = PKG + "@file:" + str(tgz).replace("\\", "/")
    return run([node, str(yarn), "add", target, "--exact"], cwd=instance)


def npm_add(instance: Path, node: str, tgz: Path) -> int:
    npm = shutil.which("npm")
    if npm:
        command = [npm, "install", str(tgz), "--save-exact", "--no-audit", "--no-fund"]
    else:
        command = [node, str(Path(node).parent / "node_modules" / "npm" / "bin" / "npm-cli.js"),
                   "install", str(tgz), "--save-exact", "--no-audit", "--no-fund"]
    return run(command, cwd=instance)


def install_adapter(instance: Path) -> None:
    tgz = latest_adapter_tgz()
    if tgz is None:
        log("release/ 里没有适配器 tgz，跳过适配器安装。")
        return
    if not instance.is_dir():
        log("没找到 Koishi 实例（%s），跳过适配器安装；可稍后用 --instance 指定。" % instance)
        return
    node = find_node()
    if not node:
        log("没有找到 Node.js，跳过适配器安装。装好 Node 20+ 后重跑本脚本。")
        return

    config = instance / "koishi.yml"
    config_backup = config.read_bytes() if config.is_file() else None

    yarn = find_yarn(instance)
    code = -1
    if yarn:
        log("检测到 Koishi Desktop（Yarn），用 yarn 安装 %s" % tgz.name)
        code = yarn_add(instance, node, yarn, tgz)
    if code != 0 and (instance / "package.json").is_file():
        log("改用 npm 安装 %s" % tgz.name)
        code = npm_add(instance, node, tgz)
    if code != 0:
        log("适配器安装失败。手动命令：")
        if yarn:
            log('  node "%s" add "%s@file:%s" --exact' % (yarn, PKG, str(tgz).replace("\\", "/")))
        else:
            log('  npm install "%s" --save-exact' % tgz)
        return

    if config_backup is not None and config.is_file() and config.read_bytes() != config_backup:
        config.write_bytes(config_backup)
        log("已还原 koishi.yml（安装过程改动过它）。")
    log("适配器 %s 已安装/覆盖，原有插件配置保留。" % tgz.name)


def write_paths(engine: Path, data: Path, port: int) -> None:
    PATHS_FILE.parent.mkdir(parents=True, exist_ok=True)
    PATHS_FILE.write_text(json.dumps({
        "engine": str(engine),
        "dataDir": str(data),
        "port": port,
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log("已写入 %s" % PATHS_FILE)


def start_bridge(python: Path, engine: Path, data: Path, port: int) -> None:
    command = [str(python), str(ROOT / "deploy" / "run_bridge.py"),
               "--engine", str(engine), "--data-dir", str(data), "--port", str(port), "--setup"]
    log("启动桥……")
    if is_windows():
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        subprocess.Popen(command, cwd=str(ROOT), creationflags=flags)
    else:
        logfile = (data / "bridge.log").open("ab")
        subprocess.Popen(command, cwd=str(ROOT), stdout=logfile, stderr=logfile, start_new_session=True)
        log("日志：%s" % (data / "bridge.log"))
    time.sleep(1.5)


def check_dependencies(python: Path, engine: Path, data: Path) -> int:
    log("检查浏览器 / 视频依赖……")
    return run([str(python), str(ROOT / "bridge" / "koishi_bridge.py"),
                "--engine", str(engine), "--data-dir", str(data), "--install-deps"])


def main() -> int:
    parser = argparse.ArgumentParser(description="douyin-hdsi 一键部署")
    parser.add_argument("--engine", default=str(default_engine()))
    parser.add_argument("--data-dir", default=str(default_data()))
    parser.add_argument("--instance", default=str(default_instance()))
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--python", default="", help="指定 Python 解释器，默认自动选择")
    parser.add_argument("--no-adapter", action="store_true")
    parser.add_argument("--no-start", action="store_true")
    parser.add_argument("--no-deps", action="store_true", help="跳过浏览器依赖检查")
    args = parser.parse_args()

    os.chdir(ROOT)
    engine = Path(args.engine).expanduser().resolve()
    data = Path(args.data_dir).expanduser().resolve()
    instance = Path(args.instance).expanduser().resolve()
    data.mkdir(parents=True, exist_ok=True)

    if args.python:
        python = Path(args.python).expanduser().resolve()
    else:
        python = bundled_python()
        if not is_windows() and python == Path(sys.executable):
            python = ensure_venv()

    log("=" * 62)
    log("douyin-hdsi setup · %s %s" % (platform.system(), platform.release()))
    log("Python : %s" % python)
    log("Engine : %s" % engine)
    log("Data   : %s" % data)
    log("Koishi : %s" % instance)
    log("=" * 62)

    install_bridge_deps(python)
    ensure_engine(engine)
    patch_engine(engine)
    if not args.no_deps:
        if check_dependencies(python, engine, data) != 0:
            log("依赖检查未全部通过；桥启动后会在设置页重试。")
    if not args.no_adapter:
        install_adapter(instance)
    write_paths(engine, data, args.port)
    if not args.no_start:
        start_bridge(python, engine, data, args.port)
    log("完成。设置页：http://127.0.0.1:%d/setup（令牌见 %s）" % (args.port, data / "bridge-token"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
