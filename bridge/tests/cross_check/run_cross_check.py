"""跨语言联调：FastAPI 桥 + Node Koishi 适配器。

用法：在 douyin-hdsi 目录执行
  python bridge/tests/cross_check/run_cross_check.py
前提：适配器已 npm install && npm run build。
"""
import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "bridge"))
sys.path.insert(0, str(ROOT / "bridge" / "tests"))

import koishi_bridge as kb
from test_bridge import FakeService
from fastapi import FastAPI, Request
import uvicorn

TOKEN = "cross-token"


class CoreHolder:
    def __init__(self, service):
        self.service = service
        self.core = kb.BridgeCore(service, service.config, logger=lambda _m: None)


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def main():
    holder = CoreHolder(FakeService())
    holder.service.browser.snapshot = {**holder.service.browser.snapshot,
                                      "peer": {**holder.service.browser.snapshot["peer"], "self_user_id": "10086"}}
    holder.service.binding = {"peer": holder.service.browser.snapshot["peer"]}
    app = kb.create_app(holder.core, TOKEN)

    @app.post("/v1/_test_publish")
    async def publish(request: Request):
        body = await request.json()
        await holder.core._publish({"key": body["peerKey"], "name": body.get("peerName", "小林")},
                                   {"key": body.get("id", "m1"), "text": body["text"], "kind": "text"})
        return {"ok": True}

    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    for _ in range(100):
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/health",
                                         headers={"authorization": f"Bearer {TOKEN}"})
            urllib.request.urlopen(req, timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    else:
        raise SystemExit("bridge server failed to start")

    env = {**os.environ, "BRIDGE_PORT": str(port), "BRIDGE_TOKEN": TOKEN,
           "NODE_PATH": str(ROOT / "packages/koishi-plugin-adapter-douyin-dm/node_modules")}
    node = subprocess.Popen(["node", "node_client.cjs"], cwd=str(Path(__file__).parent),
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in node.stdout:
        if "READY" in line:
            break
    else:
        raise SystemExit("adapter did not become ready")

    # 桥必须先进入 listening，出站才会被接受
    start_req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/control",
        data=json.dumps({"action": "start"}).encode(),
        headers={"authorization": f"Bearer {TOKEN}", "content-type": "application/json"},
        method="POST",
    )
    urllib.request.urlopen(start_req, timeout=5).read()

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/_test_publish",
        data=json.dumps({"peerKey": "peer-a", "peerName": "小林", "text": "在吗"}).encode(),
        headers={"authorization": f"Bearer {TOKEN}", "content-type": "application/json"},
        method="POST",
    )
    print("publish:", urllib.request.urlopen(req, timeout=5).read().decode())
    print("queue after publish:", holder.core.seq, len(holder.core.items))

    stdout, stderr = node.communicate(timeout=20)
    stdout = stdout.strip()
    server.should_exit = True
    time.sleep(0.5)

    print("node stdout:", stdout.strip())
    if stderr.strip():
        print("node stderr:", stderr.strip()[:500])
    if node.returncode != 0:
        raise SystemExit(f"node failed: {node.returncode}")

    received = json.loads(stdout.strip().splitlines()[-1])
    assert received["platform"] == "douyin"
    assert received["isDirect"] is True
    assert received["selfId"] == "10086"
    assert received["userId"] == "peer-a"
    assert received["channelId"] == "private:peer-a"
    assert received["content"] == "在吗"
    assert received["messageId"] == "m1"

    sends = holder.service.browser.send_calls
    assert sends, "桥没有收到适配器的发送调用"
    assert sends[-1]["text"] == "跨语言测试回复", sends
    print("cross-check ok: node adapter <-> FastAPI bridge")


if __name__ == "__main__":
    main()
