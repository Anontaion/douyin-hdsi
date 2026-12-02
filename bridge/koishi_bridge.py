#!/usr/bin/env python3
"""抖音私信 → Koishi 伴生桥。

它复用 astrbot_plugin_douyin_dm / mimi-douyin 已经验证过的浏览器层：
  · mimi_douyin.service.DouyinService 里的 BrowserWorker（Playwright DOM 自动化）
  · Ledger（消息快照对齐、指纹去重、收发账本）
但**不运行**它自带的 _monitor/_autonomous（那是 AstrBot 侧的 LLM 自动回复）。

桥只做三件事：
  1. 轮询当前已绑定私信，把「对方新发来的消息」放进本地队列；
  2. 通过本地 HTTP 把队列交给 Koishi 适配器（长轮询）；
  3. 接收 Koishi 发来的文本，调用浏览器层发送，并如实回报 sent / unknown。

协议（全部只允许回环地址 + Bearer Token）：
  GET  /v1/status                         运行状态、绑定会话、账号、游标
  GET  /v1/inbox?after=<seq>&timeout=<s>  长轮询取新消息，after=0 表示“从现在开始”
  POST /v1/send   {peerKey, text}         发送文本；结果未知时返回 state=unknown
  POST /v1/control {action}               open | current | bind | start | pause
  GET  /v1/health                         存活探针（也需令牌）

启动示例：
  python koishi_bridge.py --engine /path/to/douyin_dm --data-dir ./douyin-data --port 8788
"""
import argparse
import asyncio
import hashlib
import json
import os
import platform
import re
import secrets
import sys
import threading
import time
import uuid
import webbrowser
from collections import deque
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote

# 直接运行 bridge/koishi_bridge.py 时，脚本目录通常已在 sys.path；某些嵌入式
# Python / 启动器会丢掉它，导致 engine_patch 明明存在却 import 失败。
BRIDGE_DIR = Path(__file__).resolve().parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))


class BridgeError(Exception):
    """带 HTTP 状态与错误码的桥错误。"""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def text_digest(peer_key: str, text: str) -> str:
    return hashlib.sha256((peer_key + "\x00" + text).encode("utf-8")).hexdigest()


def compose_text(item: dict) -> str:
    """把 DOM 快照条目整理成一段可读文本。

    抖音私信的分享卡片在 DOM 里是 text + links，模型需要知道对方到底发了什么；
    视频条目即使没有文案，也要留下“分享了一个视频”的事实，避免模型瞎猜。
    """
    text = str(item.get("text") or "").strip()
    links = [str(link) for link in (item.get("links") or []) if str(link).strip()]
    kind = str(item.get("kind") or "text")
    if kind == "video" and not text:
        text = "[分享了视频]"
    if links:
        text = (text + "\n" if text else "") + "\n".join(links)
    return text[:8000]


class BridgeCore:
    """与 HTTP 框架无关的核心，便于用假 service 做单元测试。"""

    def __init__(
        self,
        service: Any,
        config: Any,
        *,
        max_chars: int = 2000,
        max_items: int = 500,
        unknown_ttl: float = 600.0,
        logger: Callable[[str], None] | None = None,
    ):
        self.service = service
        self.config = config
        self.max_chars = max_chars
        self.max_items = max_items
        self.unknown_ttl = unknown_ttl
        self.log = logger or (lambda message: print(message, flush=True))

        self.items: deque[dict] = deque(maxlen=max_items)
        self.seq = self._ledger_get("koishi:seq", 0) or 0
        self.unknown_sends: dict[str, dict] = {}
        self.listening = False
        self.state = "paused"
        self.last_error = ""
        self.peer: dict | None = None
        self.peers: dict[str, dict] = {}
        peers = self._ledger_get("koishi:peers", {}) or {}
        if isinstance(peers, dict):
            self.peers = {str(k): v for k, v in peers.items() if isinstance(v, dict)}
        self.account_id = str(config.get("account_id") or "") if hasattr(config, "get") else ""
        self.cond: asyncio.Condition | None = None
        self.task: asyncio.Task | None = None
        self.closed = False
        self._prime = True
        self._peer_count = 0
        self._prime_by_key: dict[str, bool] = {}
        self._peer_count_by_key: dict[str, int] = {}
        self._poll_cursor = 0
        self.last_outbound: dict = {}
        self.autonomy_task: asyncio.Task | None = None
        self._autonomy_peer = 0
        self.group_reply_queue: asyncio.Queue | None = None
        self.group_reply_task: asyncio.Task | None = None
        self.group_reply_pending: dict[str, dict] = {}
        self.auto_activity_task: asyncio.Task | None = None
        self.creator_task: asyncio.Task | None = None
        self._auto_lock = asyncio.Lock()
        self._auto_warned = False
        self.inbox_calls = 0

    # ── Ledger 兼容层（真实 Ledger 与测试假对象都可用）─────────────────
    def _ledger_get(self, key: str, default: Any = None) -> Any:
        ledger = getattr(self.service, "ledger", None)
        if ledger is None:
            return default
        return ledger.get(key, default)

    def _ledger_put(self, key: str, value: Any) -> None:
        ledger = getattr(self.service, "ledger", None)
        if ledger is not None:
            ledger.put(key, value)

    def _browser(self) -> Any:
        return getattr(self.service, "browser")

    # ── 生命周期 ────────────────────────────────────────────────────────
    async def start(self) -> None:
        self.cond = asyncio.Condition()
        self.task = asyncio.create_task(self._loop())
        self.autonomy_task = asyncio.create_task(self._autonomy_loop())
        self.group_reply_queue = asyncio.Queue()
        self.group_reply_task = asyncio.create_task(self._group_reply_loop())
        self.auto_activity_task = asyncio.create_task(self._auto_activity_loop())
        self.creator_task = asyncio.create_task(self._creator_loop())

    async def close(self) -> None:
        self.closed = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        if self.autonomy_task:
            self.autonomy_task.cancel()
            await asyncio.gather(self.autonomy_task, return_exceptions=True)
            self.autonomy_task = None
        if self.group_reply_task:
            self.group_reply_task.cancel()
            await asyncio.gather(self.group_reply_task, return_exceptions=True)
            self.group_reply_task = None
        for attr in ("auto_activity_task", "creator_task"):
            task = getattr(self, attr, None)
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                setattr(self, attr, None)
        try:
            await self.service.close()
        except Exception:
            pass

    def _takeover_mode(self) -> str:
        mode = str(self.config.get("takeover_mode") or "auto").strip().lower()
        return mode if mode in ("auto", "hdsi", "bridge") else "auto"

    def _bridge_persona_ready(self) -> bool:
        persona = str(self.config.get("koishi_autonomy_persona") or self.config.get("system_prompt") or "").strip()
        script = str(self.config.get("koishi_autonomy_script") or "").strip()
        return bool(persona or script)

    def _bridge_takeover_ready(self) -> bool:
        """桥是否应该生成内容；hdsi 模式始终交给 HDSI。"""
        mode = self._takeover_mode()
        if mode == "hdsi":
            return False
        model_ready = bool(str(self.config.get("api_base") or "").strip() and str(self.config.get("model") or "").strip())
        if not model_ready:
            return False
        if mode == "bridge":
            return True
        return self._bridge_persona_ready()

    def _group_ai_enabled(self) -> bool:
        """群聊是否由桥接管；没有剧本人格时 auto 模式交给 HDSI。"""
        if not self.config.get("group_persona_reply", True):
            return False
        return self._bridge_takeover_ready()

    def status(self) -> dict:
        binding = getattr(self.service, "binding", None) or self.peer or {}
        fallback_peer = (binding.get("peer") if isinstance(binding, dict) else None) if self.peers else None
        peer = self.peer or fallback_peer or next(iter(self.peers.values()), None) or {}
        if not self.account_id and isinstance(peer, dict) and peer.get("self_user_id"):
            # 重启后第一次轮询前也能给出账号 ID，适配器不必等一条消息才拿到 selfId。
            self.account_id = str(peer["self_user_id"])
        peers = [
            {"key": str(item.get("key") or key), "name": str(item.get("name") or ""),
             "conversationId": str(item.get("conversation_id") or ""),
             "type": str(item.get("conversation_type") or "private")}
            for key, item in self.peers.items()
        ]
        return {
            "state": self.state,
            "listening": self.listening,
            "bound": bool(self.peers),
            "accountId": self.account_id,
            "peer": {"key": peer.get("key", ""), "name": peer.get("name", "")} if peer else None,
            "peers": peers,
            "seq": self.seq,
            "lastError": self.last_error,
            "browserRunning": bool(
                getattr(self._browser(), "process", None)
                and getattr(self._browser().process, "returncode", None) is None
            ),
            "queue": len(self.items),
            "lastOutbound": self.last_outbound or None,
            "groupAiEnabled": self._group_ai_enabled(),
            "inboxCalls": self.inbox_calls,
            "platform": platform.system(),
            "python": platform.python_version(),
            "engineDir": getattr(self, "engine_dir", ""),
            "dataDir": getattr(self, "data_dir", ""),
            "port": getattr(self, "port", 0),
        }

    # ── 轮询 ────────────────────────────────────────────────────────────
    async def _loop(self) -> None:
        poll = max(1.0, float(self.config.get("poll_seconds", 4)))
        while not self.closed:
            if not self.listening:
                await asyncio.sleep(0.5)
                continue
            try:
                await self._ensure_browser()
                if self.peers:
                    await self._poll_all()
                else:
                    await self._poll_once()
                self.state = "listening"
                self.last_error = ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 浏览器关闭、页面切走、未绑定……
                self.state = "needs_attention"
                self.last_error = str(exc)[:300]
            await asyncio.sleep(poll)

    async def _ensure_browser(self) -> None:
        browser = self._browser()
        process = getattr(browser, "process", None)
        if not process or getattr(process, "returncode", None) is not None:
            self.log("浏览器未运行，尝试重新打开专用窗口。")
            await self.service.open_browser()

    async def _select_peer(self, peer: dict) -> None:
        args = {}
        if peer.get("conversation_id"):
            args["conversation_id"] = str(peer["conversation_id"])
        elif peer.get("name"):
            args["name"] = str(peer["name"])
        else:
            raise BridgeError("peer-unaddressable", "会话缺少可用于切换的 ID/名称，请重新绑定。", 409)
        await self._browser().call("select_conversation", args, timeout=30)

    async def _poll_all(self) -> None:
        peers = list(self.peers.values())
        if not peers:
            return
        start = self._poll_cursor % len(peers)
        for offset in range(len(peers)):
            peer = peers[(start + offset) % len(peers)]
            try:
                async with self.service.action_lock:
                    snapshot = await self._browser().call("snapshot")
                    if str((snapshot.get("peer") or {}).get("key") or "") != str(peer.get("key") or ""):
                        await self._select_peer(peer)
                        snapshot = await self._browser().call("snapshot")
                    if str((snapshot.get("peer") or {}).get("key") or "") != str(peer.get("key") or ""):
                        self.log("切换会话后标识不一致，跳过本次：%s" % str(peer.get("name") or peer.get("key")))
                        continue
                # 读取分享视频可能触发转写，不能占用浏览器 action_lock；
                # 放在锁外发布，否则 explore() 会等待自己持有的锁。
                published = await self._poll_peer(snapshot, peer)
                if published:
                    # 一轮只发布一个人的新消息，给 HDSI 一个独立的写作回合；
                    # 下一轮从下一位开始，避免两个会话在同一回合里互相污染。
                    self._poll_cursor = (start + offset + 1) % len(peers)
                    return
            except BridgeError as exc:
                self.log("轮询会话失败 %s：%s" % (str(peer.get("name") or peer.get("key")), exc))
            except Exception as exc:
                self.log("轮询会话异常 %s：%s" % (str(peer.get("name") or peer.get("key")), exc))

    async def _poll_once(self) -> None:
        snapshot = await self._browser().call("snapshot")
        self.service.check_peer(snapshot)
        peer = snapshot.get("peer") or {}
        await self._poll_peer(snapshot, peer)

    async def _poll_peer(self, snapshot: dict, peer: dict) -> None:
        key = str(peer.get("key") or "")
        if not key:
            raise BridgeError("not-ready", "当前页面没有可用的会话标识。", 409)
        prime = self._prime_by_key.get(key, True)
        self.peer = peer
        if peer.get("self_user_id"):
            self.account_id = str(peer["self_user_id"])

        items = snapshot.get("items") or []
        peer_items = [item for item in items if item.get("sender") == "peer"]
        fresh = self.service.ledger.observe(key, items, prime=prime)
        # 上游 observe() 在没有 overlap 时会“重新基线”。空会话收到第一条消息属于
        # 这种情形，会被整批吞掉；这里按“之前没有任何对方消息”识别并补发最后一条。
        if not fresh and not prime and self._peer_count_by_key.get(key, 0) == 0 and peer_items:
            fresh = [peer_items[-1]]
            self.log("空会话首条消息：按新消息处理（上游 observe 会把它当作基线）")
        self._prime_by_key[key] = False
        self._peer_count_by_key[key] = len(peer_items)
        self._peer_count = len(peer_items)
        for item in fresh:
            await self._publish(peer, item)
        return len(fresh)

    async def _read_shared_video(self, item: dict) -> str:
        """把对方分享的抖音作品先读完，把画面/转写附在消息里再交给 HDSI。"""
        links = [str(url) for url in (item.get("links") or []) if str(url).strip()]
        if not links:
            links = re.findall(r"https?://[^\s]+", compose_text(item))
        target = ""
        for link in links:
            try:
                target = self._valid_post_url(link)
                break
            except BridgeError:
                continue
        if not target:
            return ""
        cache_key = "auto:video-read:" + target
        cached = self._ledger_get(cache_key)
        if isinstance(cached, dict) and cached.get("note"):
            return "\n[视频内容（已读）]\n" + str(cached["note"])[:3000]
        try:
            result = await self.explore(target)
        except Exception as exc:
            self.log("读取分享视频失败：" + str(exc)[:200])
            return ""
        record = result.get("record") if isinstance(result.get("record"), dict) else {}
        source = result.get("source") if isinstance(result.get("source"), dict) else {}
        note = str(record.get("transcript") or source.get("description") or "").strip()
        if not note:
            return ""
        note = note[:3000]
        self._ledger_put(cache_key, {"note": note, "url": target, "at": time.time()})
        self.log("已读取分享视频：" + target + " 转写 " + str(len(note)) + " 字")
        return "\n[视频内容（已读完整画面/转写）]\n" + note

    def _remember_peer(self, peer: dict) -> None:
        key = str(peer.get("key") or "")
        if not key:
            return
        self.peers[key] = dict(peer)
        self._prime_by_key[key] = True
        self._ledger_put("koishi:peers", self.peers)
        self.log("记录会话 %s（当前共 %d 个）" % (key[:12], len(self.peers)))

    async def _publish(self, peer: dict, item: dict) -> None:
        self.seq = int(self.seq) + 1
        text = compose_text(item)
        if self.config.get("read_shared_video", True):
            video_note = await self._read_shared_video(item)
            if video_note:
                text = text.rstrip() + "\n\n" + video_note
        images = [str(url) for url in (item.get("images") or []) if str(url).strip()][:8]
        is_group = str(peer.get("conversation_type") or "private") == "group"
        record = {
            "seq": self.seq,
            "id": str(item.get("key") or item.get("native_id") or f"{peer.get('key')}:{self.seq}"),
            "peerKey": str(peer.get("key") or ""),
            "peerName": str(peer.get("name") or ""),
            "senderName": str(item.get("sender_name") or peer.get("name") or "") if is_group else str(peer.get("name") or ""),
            "senderId": str(item.get("sender_id") or "") if is_group else "",
            "conversationType": "group" if is_group else "private",
            "mentioned": bool(item.get("mentioned_bot")),
            "kind": str(item.get("kind") or "text"),
            "text": text,
            "images": images,
            "occurredAt": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z",
            "selfId": self.account_id,
        }
        self.items.append(record)
        self._ledger_put("koishi:seq", self.seq)
        if (
            is_group
            and self._group_ai_enabled()
            and str(item.get("sender") or "") != "self"
            and (not bool(self.config.get("group_persona_require_mention", False)) or bool(item.get("mentioned_bot")))
            and self.group_reply_queue is not None
        ):
            peer_key = str(record.get("peerKey") or "")
            if peer_key and peer_key not in self.group_reply_pending:
                self.group_reply_pending[peer_key] = dict(record)
                self.group_reply_queue.put_nowait(peer_key)
            elif peer_key:
                # 同一群连续来消息时只保留最新一条待回复，避免逐条刷屏。
                self.group_reply_pending[peer_key] = dict(record)
        if self.cond is not None:
            async with self.cond:
                self.cond.notify_all()
        preview = " ".join(text.split())[:120]
        label = "抖音群" if record["conversationType"] == "group" else "抖音"
        who = record['senderName'] or record['peerKey'][:12]
        if record["conversationType"] == "group":
            who = f"{record['peerName']} / {who}"
        self.log(f"来自{label} [{who}] {preview or '[非文本内容]'}")

    async def wait_items(self, after: int, timeout: float) -> dict:
        self.inbox_calls += 1
        if after <= 0:
            # 首次订阅只从“现在”开始，不回放绑定前的历史（与插件侧一致）。
            after = self.seq
        if self.cond is None:
            return {"next": after, "items": []}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        async with self.cond:
            while not self.closed:
                pending = [item for item in self.items if int(item["seq"]) > after]
                if pending:
                    return {"next": int(pending[-1]["seq"]), "items": pending}
                remain = deadline - loop.time()
                if remain <= 0:
                    return {"next": after, "items": []}
                try:
                    await asyncio.wait_for(self.cond.wait(), timeout=min(remain, 1.0))
                except asyncio.TimeoutError:
                    pass
        return {"next": after, "items": []}

    # ── 刷视频 / 作品评论 ──────────────────────────────────────────────
    @staticmethod
    def _valid_post_url(url: str) -> str:
        from urllib.parse import urlsplit
        raw = str(url or "").strip()
        parsed = urlsplit(raw)
        if parsed.scheme != "https" or parsed.username or parsed.password:
            raise BridgeError("bad-url", "只接受 https 的抖音作品链接。", 400)
        host = (parsed.hostname or "").lower()
        if host != "douyin.com" and not host.endswith(".douyin.com"):
            raise BridgeError("bad-url", "只接受 douyin.com 作品链接。", 400)
        import re
        if host == "v.douyin.com" and parsed.path.strip("/"):
            return raw
        if re.search(r"/(?:video|note)/\d{12,24}/?$", parsed.path):
            return raw
        if re.search(r"/share/(?:video|note)/\d{12,24}", parsed.path):
            return raw
        if (parsed.query and re.search(r"modal_id=\d{12,24}", parsed.query)):
            return raw
        raise BridgeError("bad-url", "链接应形如 https://www.douyin.com/video/<作品ID>，也支持 v.douyin.com 分享短链。", 400)

    @staticmethod
    def _valid_creator_url(url: str) -> str:
        from urllib.parse import urlsplit
        raw = str(url or "").strip()
        parsed = urlsplit(raw)
        if parsed.scheme != "https" or parsed.username or parsed.password:
            raise BridgeError("bad-url", "只接受 https 的抖音博主主页链接。", 400)
        host = (parsed.hostname or "").lower()
        if host != "douyin.com" and not host.endswith(".douyin.com"):
            raise BridgeError("bad-url", "只接受 douyin.com 的博主主页链接。", 400)
        if not parsed.path.startswith("/user/"):
            raise BridgeError("bad-url", "链接应形如 https://www.douyin.com/user/... 。", 400)
        return raw

    async def explore(self, url: str = "") -> dict:
        """刷一条推荐视频，或读取指定作品；返回作品信息/转写。"""
        async with self.service.action_lock:
            await self._ensure_browser()
            clean = self._valid_post_url(url) if str(url or "").strip() else ""
            activities = getattr(self.service, "activities", None)
            if activities is not None:
                result = await activities.watch(clean)
                if isinstance(result, dict):
                    return result
            # 测试/精简引擎回退：只读作品信息。
            return await self._browser().call(
                "browse", {"url": clean, "seen_ids": [], "info_only": True}, timeout=90,
            )

    async def comment(self, url: str, text: str) -> dict:
        """在指定作品下发表评论。"""
        clean = self._valid_post_url(url)
        body = str(text or "").strip()
        if not body or len(body) > 200:
            raise BridgeError("bad-comment", "评论正文应为 1～200 字。", 400)
        async with self.service.action_lock:
            await self._ensure_browser()
            receipt = await self._browser().call(
                "comment", {"url": clean, "text": body}, timeout=90,
            )
            return dict(receipt or {})

    async def reply_comment(self, url: str, target: str, text: str) -> dict:
        """点某条评论后的嵌套回复。"""
        clean = self._valid_post_url(url)
        target_text = str(target or "").strip()
        body = str(text or "").strip()
        if not target_text:
            raise BridgeError("bad-target", "需要目标评论正文来定位回复对象。", 400)
        if not body or len(body) > 200:
            raise BridgeError("bad-comment", "回复正文应为 1～200 字。", 400)
        async with self.service.action_lock:
            await self._ensure_browser()
            try:
                receipt = await self._browser().call(
                    "reply_comment", {"url": clean, "target": target_text, "text": body}, timeout=90,
                )
            except Exception as exc:
                message = str(exc)
                if "未知浏览器操作" in message or "unknown" in message.lower():
                    raise BridgeError("engine-unpatched", "抖音引擎还没有嵌套回复补丁，请重启桥以自动打补丁，或运行 deploy\\patch_engine.py。", 409)
                raise
            return dict(receipt or {})

    # ── 发送 ────────────────────────────────────────────────────────────
    async def send(self, peer_key: str, text: str) -> dict:
        peer_key = str(peer_key or "").strip()
        text = str(text or "")
        if not peer_key:
            raise BridgeError("peer-required", "缺少目标会话标识。")
        if not text.strip():
            raise BridgeError("empty-text", "空文本不发送。")
        if len(text) > self.max_chars:
            raise BridgeError(
                "text-too-long",
                f"单条文本 {len(text)} 字，超过抖音私信单条上限 {self.max_chars} 字；请在 HDSI 侧调小分段长度。",
                413,
            )
        if not self.listening:
            raise BridgeError("not-listening", "桥当前未处于监听/发送状态，请先 /v1/control start。", 409)

        digest = text_digest(peer_key, text)
        prior = self.unknown_sends.get(digest)
        if prior and time.monotonic() - prior["at"] < self.unknown_ttl:
            # 上一次发送结果未知（浏览器超时/连接中断）。抖音侧可能已经收到，
            # 这里不再点击第二次发送，直接把“未知”如实回给调用方。
            return {"state": "unknown", "deduped": True, "receipt": prior["receipt"]}

        async with self.service.action_lock:
            target = self.peers.get(peer_key)
            if target:
                await self._select_peer(target)
            elif self.peers:
                raise BridgeError("peer-mismatch", "目标会话不在已绑定列表中。", 409)

            snapshot = await self._browser().call("snapshot")
            if not snapshot.get("ready") or not snapshot.get("direction_proven"):
                raise BridgeError("not-ready", snapshot.get("reason", "尚未确认私信收发方向。"), 409)
            peer = snapshot.get("peer") or {}
            if str(peer.get("key") or "") != peer_key:
                raise BridgeError("peer-mismatch", "当前打开的私信已不是目标会话，请恢复绑定。", 409)


            job = uuid.uuid4().hex
            if self.service.ledger.outbox(job, text) is None:
                raise BridgeError("duplicate", "这条回复已经提交过，不重复发送。", 409)
            receipt = await self._browser().call("send", {"peer_key": peer_key, "text": text}, timeout=20)
            state = str((receipt or {}).get("state") or "unknown")
            self.service.ledger.job(job, state)
            if state != "sent":
                self.unknown_sends[digest] = {"at": time.monotonic(), "receipt": receipt}
                self.log(f"发送结果未知 peer={peer_key[:12]} receipt={state}")
                return {"state": "unknown", "deduped": False, "receipt": receipt}
            self.unknown_sends.pop(digest, None)
            self.last_outbound = {
                "peerKey": peer_key[:12],
                "name": str(peer.get("name") or ""),
                "chars": len(text),
                "preview": text[:40],
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            self.log(f"发往抖音 [{peer.get('name') or peer_key[:12]}] {text[:80]!r}")
            return {"state": "sent", "deduped": False, "receipt": receipt}

    # ── 自动刷视频 / 关注博主 / 评论 / 分享 ─────────────────────────────
    async def _auto_activity_loop(self) -> None:
        while not self.closed:
            try:
                interval = max(1.0, float(self.config.get("auto_activity_interval_minutes", 60))) * 60
            except (TypeError, ValueError):
                interval = 3600
            await asyncio.sleep(interval)
            if self.closed or not self.listening or not self.config.get("auto_activity_enabled"):
                continue
            if not self._bridge_takeover_ready():
                self._warn_auto_model_once()
                continue
            try:
                async with self._auto_lock:
                    result = await self.explore("")
                    await self._auto_decide_and_act(result, "推荐视频", allow_comment=bool(self.config.get("auto_activity_comment")))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log("自动刷视频失败：" + str(exc)[:260])

    async def _creator_loop(self) -> None:
        while not self.closed:
            try:
                interval = max(1.0, float(self.config.get("watch_creator_interval_minutes", 30))) * 60
            except (TypeError, ValueError):
                interval = 1800
            await asyncio.sleep(interval)
            if self.closed or not self.listening or not self.config.get("watch_creator_enabled"):
                continue
            url = str(self.config.get("watch_creator_url") or "").strip()
            if not url:
                continue
            if not self._bridge_takeover_ready():
                self._warn_auto_model_once()
                continue
            try:
                async with self._auto_lock:
                    latest = await self.creator_latest(url)
                    candidates = [item for item in (latest.get("posts") or []) if isinstance(item, dict)]
                    if not candidates:
                        candidates = [latest] if latest.get("url") else []
                    chosen = None
                    for item in candidates:
                        post_url = str(item.get("url") or "")
                        seen_key = "auto:creator:" + str(item.get("post_id") or post_url)
                        if post_url and not self._ledger_get(seen_key):
                            chosen = item
                            self._ledger_put(seen_key, {"at": time.time(), "url": post_url})
                            break
                    if not chosen:
                        continue
                    post_url = str(chosen.get("url") or "")
                    result = await self.explore(post_url)
                    await self._auto_decide_and_act(
                        result, "关注博主更新", allow_comment=bool(self.config.get("watch_creator_comment")),
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log("关注博主检查失败：" + str(exc)[:260])

    def _auto_model_ready(self) -> bool:
        return bool(str(self.config.get("api_base") or "").strip() and str(self.config.get("model") or "").strip())

    def _warn_auto_model_once(self) -> None:
        if not self._auto_warned:
            self._auto_warned = True
            self.log("自动活动/桥接管暂不执行：接管方式为 HDSI，或未配置人格剧本/模型。")

    async def _auto_decide_and_act(self, result: dict, reason: str, *, allow_comment: bool) -> None:
        if not self.listening or not isinstance(result, dict):
            return
        record = result.get("record") if isinstance(result.get("record"), dict) else {}
        source = result.get("source") if isinstance(result.get("source"), dict) else {}
        url = str(record.get("url") or source.get("url") or source.get("source") or "")
        transcript = str(record.get("transcript") or "").strip()
        description = str(source.get("description") or source.get("text") or "").strip()
        content = transcript or description
        if not url or not content:
            self.log(f"自动活动跳过（{reason}）：没有读到作品正文/画面。")
            return
        target = str(self.config.get("auto_activity_share_peer") or "").strip()
        target_name = str((self.peers.get(target) or {}).get("name") or "")
        persona = str(self.config.get("koishi_autonomy_persona") or self.config.get("system_prompt") or "").strip()
        script = str(self.config.get("koishi_autonomy_script") or "").strip()
        persona = persona or "你是一个真实、有自己审美的普通抖音用户，不是客服或营销号。"
        can_comment = allow_comment and bool(self.config.get("allow_public_comments", False))
        can_share = bool(target and target_name)
        prompt = (
            f"你刚刚在抖音{reason}，读到的作品如下。\n"
            f"作品链接：{url}\n"
            f"画面/转写/描述：\n{content[:5000]}\n"
            f"人格：\n{persona[:2500]}\n"
            f"剧本/当前剧情：\n{script[:2000]}\n"
            f"可分享对象：{target_name or '无'}\n"
            "像真人刷到视频后判断：要不要公开评论、要不要把这个视频分享给对方并说一句自己的看法。\n"
            "只返回一个 JSON 对象，不要 Markdown："
            '{"action":"comment"或"share"或"none","text":"要发的内容"}。\n'
            "规则：comment 只在允许时使用，1～200 字，必须针对作品具体内容，不要泛泛夸奖；"
            "share 时 text 要包含作品链接和一句自然、有个人见解的话，不超过 300 字；"
            "没兴趣就 none。不要暴露 AI、不要写营销号排比句、不要硬凑情绪。"
        )
        if not can_comment:
            prompt += " 本次不允许公开评论。"
        if not can_share:
            prompt += " 本次没有可分享对象，不要返回 share。"
        response = await self.service.context.llm_generate(
            chat_provider_id="chat",
            contexts=[
                {"role": "system", "content": persona[:4000]},
                {"role": "user", "content": prompt},
            ],
            max_tokens=400,
        )
        raw = str(getattr(response, "completion_text", "") or "").strip()
        raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            decision = json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                self.log("自动活动：模型没有返回 JSON，跳过本轮。")
                return
            decision = json.loads(match.group(0))
        action = str(decision.get("action") or "none").lower()
        text = str(decision.get("text") or "").strip()
        if action == "comment" and can_comment:
            if not text or len(text) > 200:
                self.log("自动评论跳过：正文应为 1～200 字。")
                return
            receipt = await self.comment(url, text)
            self.log(f"自动评论已提交 [{reason}] {url} state={receipt.get('state')} text={text[:60]!r}")
            return
        if action == "share" and can_share:
            if not text:
                return
            if url not in text:
                text = text.rstrip() + "\n" + url
            await self.send(target, text[:2000])
            self.log(f"自动分享 [{reason}] -> {target_name} {text[:80]!r}")
            return
        self.log(f"自动活动：{reason} 本轮不操作")

    async def creator_latest(self, url: str) -> dict:
        clean = self._valid_creator_url(url)
        async with self.service.action_lock:
            await self._ensure_browser()
            try:
                receipt = await self._browser().call("creator_latest", {"url": clean}, timeout=90)
            except Exception as exc:
                message = str(exc)
                if "未知浏览器操作" in message or "unknown" in message.lower():
                    raise BridgeError("engine-unpatched", "抖音引擎还没有博主主页补丁，请重启桥或运行 deploy/patch_engine.py。", 409)
                raise
            return dict(receipt or {})

    # ── 群聊人格回复 ───────────────────────────────────────────────────
    async def _group_reply_loop(self) -> None:
        while not self.closed and self.group_reply_queue is not None:
            peer_key = await self.group_reply_queue.get()
            record = self.group_reply_pending.pop(peer_key, None)
            if record is None:
                continue
            try:
                await self._group_persona_reply(record)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log("AI群聊回复失败：" + str(exc)[:260])

    async def _group_persona_reply(self, record: dict) -> None:
        if not self.listening or not self._group_ai_enabled():
            return
        peer_key = str(record.get("peerKey") or "")
        peer = self.peers.get(peer_key) or {}
        if not peer_key or str(peer.get("conversation_type") or "") != "group":
            return
        persona = str(self.config.get("koishi_autonomy_persona") or self.config.get("system_prompt") or "").strip()
        script = str(self.config.get("koishi_autonomy_script") or "").strip()
        persona = persona or "你是抖音群里的普通成员，按剧本自然接话，不要像客服。"
        rows = [item for item in self.items if str(item.get("peerKey") or "") == peer_key][-10:]
        history = "\n".join(
            "[" + str(item.get("senderName") or "群成员") + "] " + str(item.get("text") or "")[:400]
            for item in rows
        )
        prompt = (
            "你在抖音群里，按下面的人格和剧本自然接话。\n"
            f"群名：{record.get('peerName') or peer_key}\n"
            f"人格：\n{persona[:3000]}\n"
            f"剧本/当前剧情：\n{script[:3000]}\n"
            f"最近群消息：\n{history[-2500:]}\n"
            f"刚刚需要你回应的是 [{record.get('senderName') or '群成员'}]：{str(record.get('text') or '')[:800]}\n"
            "只输出要发到群里的纯文本，不要 JSON、不要解释、不要加引号；像群成员一样自然，不超过 800 字。"
        )
        response = await self.service.context.llm_generate(
            chat_provider_id="chat",
            contexts=[
                {"role": "system", "content": persona[:4000]},
                {"role": "user", "content": prompt},
            ],
            max_tokens=700,
        )
        raw = str(getattr(response, "completion_text", "") or "").strip()
        raw = raw.removeprefix("```").removesuffix("```").strip().strip('"').strip()
        if not raw:
            return
        await self.send(peer_key, raw[:2000])
        self.log(f"AI群聊回复 [{record.get('peerName') or peer_key}] {raw[:80]!r}")

    # ── AI 自主接管 ─────────────────────────────────────────────────────
    async def _autonomy_loop(self) -> None:
        while not self.closed:
            try:
                interval = max(1.0, float(self.config.get("autonomy_interval_minutes", 30))) * 60
            except (TypeError, ValueError):
                interval = 1800
            await asyncio.sleep(interval)
            if self.closed:
                return
            if not self._bridge_takeover_ready():
                continue
            if not self.config.get("autonomy_enabled") or not self.listening:
                continue
            try:
                await self._autonomy_tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.log("AI自主接管失败：" + str(exc)[:260])

    async def _autonomy_tick(self) -> None:
        peers = list(self.peers.values())
        if not peers:
            return
        peer = peers[self._autonomy_peer % len(peers)]
        self._autonomy_peer += 1
        peer_key = str(peer.get("key") or "")
        if not peer_key:
            return
        observation = ""
        if bool(self.config.get("koishi_autonomy_browse", False)):
            result = await self.explore("")
            record = result.get("record") if isinstance(result, dict) else None
            source = result.get("source") if isinstance(result, dict) else result
            if isinstance(record, dict):
                observation = "作品：" + str(record.get("url") or "") + "\n" + str(record.get("transcript") or "")[:900]
            elif isinstance(source, dict):
                observation = "作品：" + str(source.get("source") or source.get("url") or "") + "\n" + str(source.get("description") or "")[:900]
        persona = str(self.config.get("koishi_autonomy_persona") or self.config.get("system_prompt") or "").strip()
        script = str(self.config.get("koishi_autonomy_script") or "").strip()
        if not persona:
            raise BridgeError("autonomy-persona", "请先在设置页填写自主接管的人格。", 409)
        names = "、".join(str(item.get("name") or item.get("key") or "") for item in peers)
        prompt = (
            "现在是你自主接管抖音的时刻，不需要用户先发消息。\n"
            f"当前会话：{peer.get('name') or peer_key}（{peer_key}），类型：{peer.get('conversation_type') or 'private'}。\n"
            f"可操作会话：{names}\n"
            f"人格：\n{persona[:3000]}\n"
            f"剧本/当前剧情：\n{script[:3000]}\n"
            + (f"你刚实际读到的作品：\n{observation}\n" if observation else "")
            + "只返回一个 JSON 对象，不要 Markdown："
            '{"action":"message"或"comment"或"none","peerKey":"目标会话 key","text":"要发送的消息/评论正文","url":"评论作品链接（仅 comment 时需要）"}。'
            "规则：不要编造没有读到的作品；没有合适动作就返回 none；message 不超过 800 字；comment 1～200 字。"
        )
        response = await self.service.context.llm_generate(
            chat_provider_id="chat",
            contexts=[
                {"role": "system", "content": persona[:4000]},
                {"role": "user", "content": prompt},
            ],
            max_tokens=700,
        )
        raw = str(getattr(response, "completion_text", "") or "").strip()
        raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            decision = json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, re.S)
            if not match:
                self.log("自动活动：模型没有返回 JSON，跳过本轮。")
                return
            decision = json.loads(match.group(0))
        action = str(decision.get("action") or "none").lower()
        if action == "none":
            self.log("AI自主：本轮不操作")
            return
        target_key = str(decision.get("peerKey") or peer_key)
        if target_key not in self.peers:
            raise BridgeError("autonomy-peer", f"AI 选择了未知会话：{target_key}", 409)
        if action == "message":
            text = str(decision.get("text") or "").strip()
            if not text:
                return
            await self.send(target_key, text[:2000])
            self.log(f"AI自主：发往 {self.peers[target_key].get('name') or target_key} {text[:80]!r}")
            return
        if action == "comment":
            if not bool(self.config.get("allow_public_comments", False)):
                self.log("AI自主：评论动作被 allow_public_comments=false 拦截")
                return
            url = str(decision.get("url") or "").strip()
            text = str(decision.get("text") or "").strip()
            if not url or not text:
                return
            receipt = await self.comment(url, text)
            self.log(f"AI自主：评论 {url} -> {receipt.get('state')}")
            return
        self.log(f"AI自主：忽略未知动作 {action!r}")

    # ── 控制 ────────────────────────────────────────────────────────────
    async def control(self, action: str) -> dict:
        browser = self._browser()
        if action == "open":
            await self.service.open_browser()
            self.state = "opened"
            return self.status()
        if action == "current":
            snapshot = await browser.call("snapshot")
            return {key: snapshot.get(key) for key in ("ready", "reason", "peer", "direction_proven") if key in snapshot}
        if action == "bind":
            result = await self.service.control("bind")
            peer = (result or {}).get("peer") or {}
            self._remember_peer(peer)
            self.peer = peer
            if peer.get("self_user_id"):
                self.account_id = str(peer["self_user_id"])
            self.state = "bound"
            self._prime_by_key[str(peer.get("key") or "")] = True
            return {"bound": True, "peer": peer, "peers": self.status()["peers"], "status": self.status()}
        if action == "start":
            snapshot = await browser.call("snapshot")
            if not snapshot.get("ready") or not snapshot.get("direction_proven"):
                raise BridgeError("not-ready", snapshot.get("reason", "尚未确认私信收发方向。"), 409)
            peer = snapshot.get("peer") or {}

            if not self.peers:
                self._remember_peer(peer)
            self.peer = peer
            if peer.get("self_user_id"):
                self.account_id = str(peer["self_user_id"])
            self.listening = True
            self.state = "listening"
            self.last_error = ""
            return self.status()
        if action == "pause":
            self.listening = False
            self.state = "paused"
            return self.status()
        raise BridgeError("unknown-action", f"不支持的操作：{action}", 404)

    async def conversations(self) -> dict:
        """列出抖音消息列表里的会话，供按昵称/群名/会话 ID 绑定。"""
        async with self.service.action_lock:
            await self._ensure_browser()
            try:
                return dict(await self._browser().call("conversations", {}, timeout=30) or {})
            except Exception:
                # 兼容个别旧 worker：退回 snapshot 的 conversations_only 模式。
                return dict(await self._browser().call("snapshot", {"conversations_only": True}, timeout=30) or {})

    async def bind_match(self, query: str) -> dict:
        """按昵称、抖音号/会话 ID、群名称匹配并绑定一个会话。"""
        q = str(query or "").strip()
        if not q:
            raise BridgeError("bind-query", "请输入昵称、抖音号/会话 ID 或群名称。", 400)
        listed = await self.conversations()
        rows = [item for item in (listed.get("conversations") or []) if isinstance(item, dict)]
        if not rows:
            raise BridgeError("bind-empty", "消息列表里没有可绑定会话，请先打开抖音消息页。", 409)
        def fields(item):
            return (
                str(item.get("name") or "").strip(),
                str(item.get("conversation_id") or "").strip(),
                str(item.get("key") or "").strip(),
                str(item.get("link") or "").strip(),
            )
        exact = [item for item in rows if q in fields(item)]
        contains = [item for item in rows if any(q in field for field in fields(item) if field)]
        matches = exact or contains
        if not matches:
            raise BridgeError("bind-not-found", f"没有找到昵称/会话 ID/群名包含“{q}”的会话。", 404)
        if len(matches) > 1:
            names = "；".join(str(item.get("name") or item.get("conversation_id") or "") for item in matches[:8])
            raise BridgeError("bind-ambiguous", f"匹配到多个会话，请输入更完整的名称或会话 ID：{names}", 409)
        target = matches[0]
        conversation_id = str(target.get("conversation_id") or "").strip()
        name = str(target.get("name") or "").strip()
        args = {"conversation_id": conversation_id} if conversation_id else {"name": name}
        async with self.service.action_lock:
            await self._ensure_browser()
            await self._browser().call("select_conversation", args, timeout=30)
            snapshot = await self._browser().call("snapshot")
        peer = snapshot.get("peer") or {}
        if not snapshot.get("ready") or not peer.get("key"):
            raise BridgeError("bind-not-ready", "会话已选中，但页面还没有确认可收发；请手动点开该会话后重试。", 409)
        self._remember_peer(peer)
        self.peer = peer
        if peer.get("self_user_id"):
            self.account_id = str(peer["self_user_id"])
        self.state = "bound"
        self._prime_by_key[str(peer.get("key") or "")] = True
        return {"bound": True, "peer": peer, "peers": self.status()["peers"]}

    async def unbind(self, key: str) -> dict:
        """取消一个已绑定会话，不影响其他会话。"""
        clean = str(key or "").strip()
        if not clean or clean not in self.peers:
            raise BridgeError("unbind-missing", "这个会话不在已绑定列表里。", 404)
        removed = self.peers.pop(clean)
        self._prime_by_key.pop(clean, None)
        self._peer_count_by_key.pop(clean, None)
        self._ledger_put("koishi:peers", self.peers)
        if str((self.peer or {}).get("key") or "") == clean:
            self.peer = next(iter(self.peers.values()), None)
        if not self.peers:
            self.listening = False
            self.state = "paused"
        self.log("取消绑定 %s（剩余 %d 个会话）" % (str(removed.get("name") or clean)[:30], len(self.peers)))
        return {"removed": removed, "peers": self.status()["peers"], "status": self.status()}

    async def switch_peer(self, key: str) -> dict:
        """只切换当前浏览器会话，不改变已绑定列表。"""
        clean = str(key or "").strip()
        if clean not in self.peers:
            raise BridgeError("switch-missing", "这个会话不在已绑定列表里。", 404)
        peer = self.peers[clean]
        async with self.service.action_lock:
            await self._ensure_browser()
            await self._select_peer(peer)
            snapshot = await self._browser().call("snapshot")
        current = snapshot.get("peer") or {}
        if str(current.get("key") or "") != clean:
            raise BridgeError("switch-mismatch", "页面切换后会话标识不一致，请手动点开该会话。", 409)
        self.peer = current
        self.state = "bound"
        return {"peer": current, "status": self.status()}

    # ── 供 HTTP 层使用的包装 ────────────────────────────────────────────
    async def inbox(self, after: int, timeout: float) -> dict:
        return await self.wait_items(after, timeout)


def load_or_create_token(data_dir: Path, explicit: str = "") -> str:
    if explicit:
        return explicit
    token_file = data_dir / "bridge-token"
    if token_file.exists():
        return token_file.read_text("utf-8").strip()
    token = secrets.token_urlsafe(32)
    data_dir.mkdir(parents=True, exist_ok=True)
    token_file.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(token_file, 0o600)
    except OSError:
        pass
    return token


def build_engine(engine_path: str = ""):
    """导入 mimi_douyin。engine_path 指向 astrbot_plugin_douyin_dm / mimi-douyin 仓库根目录。"""
    if engine_path:
        sys.path.insert(0, str(Path(engine_path).expanduser().resolve()))
    try:
        from mimi_douyin.config import Settings  # noqa: F401
        from mimi_douyin.service import DouyinService  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            "找不到 mimi_douyin。请先克隆 astrbot_plugin_douyin_dm（或 mimi-douyin）仓库，"
            "再用 --engine 指向它；例如：\n"
            "  python koishi_bridge.py --engine ../astrbot_plugin_douyin_dm --data-dir ./douyin-data\n"
            f"原始错误：{exc}"
        )
    return Settings, DouyinService


SETUP_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<title>抖音私信接入 · 群聊 / 视频 / 评论</title>
<style>
:root{color-scheme:light;--ink:#17212b;--muted:#6b7684;--line:#e3e8ef;--brand:#2563eb;--brand2:#0ea5e9;--ok:#15803d;--warn:#b45309;--danger:#dc2626;--bg:#f4f7fb}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;max-width:1020px;margin:28px auto;padding:0 20px 40px;color:var(--ink);line-height:1.55;background:var(--bg)}
.hero{background:linear-gradient(135deg,#0f172a 0%,#1e3a8a 55%,#0369a1 100%);color:#fff;border-radius:18px;padding:22px 24px;box-shadow:0 14px 34px rgba(15,23,42,.16);margin-bottom:18px}
.hero h1{font-size:24px;margin:0 0 6px;letter-spacing:.3px}
.hero p{margin:0;color:#cbd5e1;font-size:14px}
.pills{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
.pill{display:inline-flex;align-items:center;gap:6px;background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.22);padding:5px 10px;border-radius:999px;font-size:12px;color:#e2e8f0}
.pill.dot::before{content:"";width:7px;height:7px;border-radius:50%;background:#94a3b8}
.pill.ok::before{background:#4ade80}.pill.warn::before{background:#fbbf24}.pill.err::before{background:#f87171}
h1{font-size:22px;margin:0 0 6px}
p.muted{color:var(--muted);margin:8px 0 0;font-size:13px}
.row{display:flex;flex-wrap:wrap;gap:9px;margin:14px 0;align-items:center}
form{display:inline}
button{padding:9px 14px;border:1px solid var(--line);border-radius:10px;background:#fff;cursor:pointer;font-size:14px;color:var(--ink);transition:.15s}
button:hover{background:#f1f5f9;transform:translateY(-1px)}
button.primary{background:linear-gradient(135deg,var(--brand),var(--brand2));border-color:transparent;color:#fff;font-weight:600}
button.small{padding:5px 9px;font-size:12px;border-radius:8px}
button.danger{color:var(--danger);border-color:#fecaca;background:#fff5f5}
input,textarea,select{padding:9px 11px;border:1px solid var(--line);border-radius:10px;font-size:14px;font-family:inherit;background:#fff}
input{min-width:260px}
textarea{width:100%;min-height:64px;margin-top:8px;resize:vertical}
.form-block{display:block;margin:10px 0;padding-top:10px;border-top:1px dashed var(--line)}
.bind-form{display:flex;gap:8px;align-items:center;flex:1;min-width:300px}
label{display:block;margin:9px 0;font-size:14px}
label input[type=checkbox]{min-width:auto;margin-right:6px}
.card{border:1px solid var(--line);border-radius:14px;padding:15px 17px;background:#fff;margin:14px 0;box-shadow:0 4px 16px rgba(15,23,42,.04);white-space:normal}
.card pre,.card .status-text{white-space:pre-wrap}
.card strong{font-size:15px}
.peer-row{display:flex;gap:9px;align-items:center;padding:9px 0;border-bottom:1px solid #eef1f4;flex-wrap:wrap}
.peer-row:last-child{border-bottom:0}
.peer-actions{display:flex;gap:6px;margin-left:auto}
.badge{display:inline-block;padding:3px 9px;border-radius:999px;background:#eef5ff;color:#0b63ce;font-size:12px;font-weight:600}
.badge.group{background:#fff4e5;color:#a85800}
.k{color:var(--muted);display:inline-block;min-width:96px}
summary{cursor:pointer;font-weight:700}
pre{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:10px;overflow:auto;font-size:12px}
.err{color:var(--danger);white-space:pre-wrap}
.ok{color:var(--ok)}
.status-text{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:12px;font-size:13px;line-height:1.7}
.tabs{position:sticky;top:0;z-index:6;display:flex;gap:6px;flex-wrap:wrap;padding:10px 2px;margin:-6px 0 10px;background:rgba(244,247,251,.94);backdrop-filter:blur(8px);border-bottom:1px solid var(--line)}
.tabs a{padding:6px 11px;border-radius:999px;background:#fff;border:1px solid var(--line);font-size:13px;color:var(--ink);text-decoration:none}
.tabs a:hover{border-color:#bfdbfe;background:#eff6ff}
.card h2{margin:0;font-size:16px;display:flex;align-items:center;gap:8px}
.card h2 .step{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:50%;background:linear-gradient(135deg,var(--brand),var(--brand2));color:#fff;font-size:12px;font-weight:700}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:4px}
.card-head .hint{font-size:12px;color:var(--muted)}
.env-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:10px;margin-top:10px}
.env-item{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:10px 12px}
.env-item .label{font-size:12px;color:var(--muted);margin-bottom:2px}
.env-item .value{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:13px;word-break:break-all}
.env-item .value a{color:var(--brand)}
.empty{color:var(--muted);font-size:13px;padding:8px 0}
.peer-row .who{font-weight:600}
@media(max-width:640px){body{margin:12px auto;padding:0 12px}input{min-width:100%;width:100%}.peer-actions{margin-left:0;width:100%}.tabs{position:static}}
</style>
</head>
<body>
<div class="hero">
<h1>抖音私信接入 · 群聊 / 视频 / 评论</h1>
<p>只允许本机访问。首次使用：打开抖音窗口 → 扫码登录 → 进入私信或群聊 → 绑定；多个对象会分别出现在“已绑定会话”里。最后点“开始监听”。</p>
<div class="pills">__HERO_PILLS__</div>
</div>
__MESSAGE__
<nav class="tabs">
<a href="#connect">连接</a><a href="#binding">会话绑定</a><a href="#ai">AI 接管</a><a href="#browser">浏览器</a><a href="#activity">自动活动</a><a href="#diy">节奏</a><a href="#env">运行环境</a><a href="/setup/conversations?token=__TOKEN_QUERY__">浏览可绑定会话 →</a>
</nav>
<div class="card" id="connect">
<h2><span class="step">1</span>连接抖音</h2>
<div class="card-head"><span class="hint">先打开窗口扫码，回到目标私信/群聊后绑定，最后开始监听；窗口和本页都要保持打开。</span></div>
<div class="row">
<form method="post" action="/setup/control?token=__TOKEN_QUERY__&amp;action=open"><button class="primary">打开抖音窗口</button></form>
<form method="post" action="/setup/control?token=__TOKEN_QUERY__&amp;action=bind"><button>绑定当前会话</button></form>
<form method="post" action="/setup/bind-match?token=__TOKEN_QUERY__" class="bind-form"><input name="query" placeholder="昵称 / 抖音号 / 会话 ID / 群名称"><button>匹配并绑定</button></form>
<form method="post" action="/setup/control?token=__TOKEN_QUERY__&amp;action=start"><button>开始监听</button></form>
<form method="post" action="/setup/control?token=__TOKEN_QUERY__&amp;action=pause"><button>暂停</button></form>
<form method="get" action="/setup"><input type="hidden" name="token" value="__TOKEN_RAW__"><button>刷新状态</button></form>
<a href="/setup/conversations?token=__TOKEN_QUERY__"><button type="button">浏览可绑定会话</button></a>
<a href="#binding"><button type="button">去会话绑定</button></a>
</div>
</div>
<details class="card">
<summary>高级自动化：刷视频 / 作品评论 / 嵌套回复</summary>
<div class="form-block">
<form method="post" action="/setup/explore?token=__TOKEN_QUERY__"><input name="url" placeholder="作品链接可留空，留空=推荐页刷一条"><button>刷一条视频</button></form>
<form method="post" action="/setup/comment?token=__TOKEN_QUERY__" class="form-block">
<input name="url" placeholder="https://www.douyin.com/video/作品ID">
<textarea name="text" maxlength="200" placeholder="评论正文 1～200 字"></textarea>
<button>在作品下发表评论</button>
</form>
<p class="muted">评论是作品下的公开评论；不是点某条评论的嵌套回复。自动化操作有账号风控风险，请人工控制频率。</p>
</div>
<div class="form-block">
<strong>评论区嵌套回复</strong>
<form method="post" action="/setup/reply?token=__TOKEN_QUERY__">
<input name="url" placeholder="https://www.douyin.com/video/作品ID">
<input name="target" placeholder="目标评论正文（用来定位回复对象）">
<textarea name="text" maxlength="200" placeholder="回复正文 1～200 字"></textarea>
<button>回复这条评论</button>
</form>
<p class="muted">会点目标评论下的“回复”再提交；抖音评论 DOM 变化时可能定位失败，失败不会乱发。</p>
</div>
</details>
<div class="card" id="ai">
<h2><span class="step">3</span>AI 接管</h2>
__AI_FORM__
<p class="muted">自主接管只在勾选并保存后按间隔执行；默认关闭，不会和 HDSI 的普通回复抢同一轮。</p>
</div>
<div class="card" id="browser">
<h2><span class="step">4</span>浏览器资源</h2>
__BROWSER_FORM__
<p class="muted">低内存模式会关闭 GPU/同步/扩展并限制渲染进程，窗口默认 960×720；改后重启桥生效。浏览器路径可填 Chromium 便携版等更小的程序，留空自动用 Edge/Chrome。</p>
</div>
<div class="card" id="binding">
<h2><span class="step">2</span>已绑定会话</h2>
__PEERS_HTML__
<p class="muted">支持昵称、抖音号/会话 ID、群名称匹配；同名会话请填更完整的名称。</p>
</div>
<div class="card" id="activity">
<h2><span class="step">5</span>自动刷视频 / 关注博主 / 分享</h2>
__ACTIVITY_FORM__
<p class="muted">AI 自动判断是否评论或分享；公开评论还需在上方“AI 自主接管”里打开“允许 AI 自主发表公开评论”。收到分享视频时可先读完整画面/转写。</p>
</div>
<div class="card" id="diy">
<h2><span class="step">6</span>响应节奏 / 更多 DIY</h2>
__DIY_FORM__
<p class="muted">轮询间隔越短越及时，但会增加浏览器读取频率；建议 3～8 秒。其它开关在上面各卡片里按需勾选。</p>
</div>
<div class="card" id="env">
<h2><span class="step">7</span>运行环境</h2>
__ENV_GRID__
<p class="muted">排查时把这个卡片的内容连同桥日志一起发给作者（QQ 2795960185）。</p>
</div>
<div class="card __STATUS_CLASS__"><h2>运行状态</h2><div class="status-text">__STATUS_TEXT__</div></div>
<p class="muted">页面不会自动刷新；需要最新状态时点“刷新状态”。按钮通过本机 HTTP 接口执行，不依赖浏览器脚本。</p>
</body>
</html>
"""


def render_setup(core: "BridgeCore", token: str, message: str = "", error: str = "") -> str:
    status = core.status()
    peer = status.get("peer") or {}
    peers = status.get("peers") or []
    peer_text = f"{peer.get('key', '')} / {peer.get('name', '')}" if peer else "未绑定"
    state_label = {
        "listening": "监听中",
        "paused": "已暂停",
        "bound": "已绑定，等待开始监听",
        "opened": "抖音窗口已打开",
        "needs_attention": "需要处理",
    }.get(str(status.get("state") or ""), "未知")
    mode = core._takeover_mode()
    mode_label = {"auto": "自动", "hdsi": "始终 HDSI", "bridge": "始终桥"}.get(mode, mode)
    if not core.config.get("group_persona_reply", True):
        group_label = "关（已关闭）"
    elif mode == "hdsi":
        group_label = "关（按设置始终交给 HDSI）"
    elif core._group_ai_enabled():
        group_label = "开（由桥" + ("按人格/剧本" if core._bridge_persona_ready() else "用通用人设") + "回复）"
    else:
        group_label = "关（" + ("未配置人格/剧本，群聊走 HDSI" if not core._bridge_persona_ready() else "模型未配置，群聊走 HDSI") + "）"
    lines = [
        "状态：" + state_label,
        "监听：" + ("是" if status.get("listening") else "否"),
        "账号：" + str(status.get("accountId") or "未知"),
        "浏览器：" + ("运行中" if status.get("browserRunning") else "未运行"),
        "已绑定会话：" + str(len(peers)),
    ]
    for item in peers:
        label = str(item.get("name") or item.get("key") or "").strip()
        kind = "群聊" if str(item.get("type") or "private") == "group" else "私聊"
        key = str(item.get("key") or "")[:8]
        lines.append(f"  - [{kind}] {label}" + (f" · {key}" if key else ""))
    lines.extend([
        "接管方式：" + mode_label,
        "AI 自主接管：" + ("开" if core.config.get("autonomy_enabled") and core._bridge_takeover_ready() else "关")
        + ("（HDSI 接管或未配置模型/人格）" if core.config.get("autonomy_enabled") and not core._bridge_takeover_ready() else "")
        + " / 间隔 " + str(core.config.get("autonomy_interval_minutes", 30)) + " 分钟"
        + (" / 模型 " + str(core.config.get("model") or "未设置")),
        "群聊人格回复：" + group_label,
        "自动刷视频：" + ("开" if core.config.get("auto_activity_enabled") else "关")
        + (" / 自动评论" if core.config.get("auto_activity_comment") else "")
        + (f" / 分享给 {((core.peers.get(str(core.config.get('auto_activity_share_peer') or '')) or {}).get('name') or '未选择')}" if core.config.get("auto_activity_share_peer") else ""),
        "关注博主更新：" + ("开" if core.config.get("watch_creator_enabled") else "关")
        + (" / 自动评论" if core.config.get("watch_creator_comment") else ""),
        "浏览器：" + ("低内存模式" if core.config.get("browser_lite", True) else "标准模式")
        + (" / 无窗口" if core.config.get("browser_headless") else " / 有窗口")
        + f" · {core.config.get('browser_window_width') or 960}×{core.config.get('browser_window_height') or 720}",
    ])
    if status.get("lastError"):
        lines.append("错误：" + str(status.get("lastError")))
    text = "\n".join(lines)
    if error:
        banner = f'<div class="card err">{escape(error)}</div>'
        status_class = "err"
    elif message:
        banner = f'<div class="card ok">{escape(message)}</div>'
        status_class = ""
    else:
        banner = ""
        status_class = "err" if status.get("lastError") else ""
    hero_pills = (
        '<span class="pill dot ' + ('ok' if status.get("listening") else 'warn') + '">' + escape(state_label) + '</span>'
        '<span class="pill dot ' + ('ok' if status.get("listening") else 'warn') + '">监听 ' + ('开' if status.get("listening") else '关') + '</span>'
        '<span class="pill dot ' + ('ok' if peers else 'warn') + '">会话 ' + str(len(peers)) + '</span>'
        '<span class="pill dot ' + ('ok' if status.get("browserRunning") else 'warn') + '">浏览器 ' + ('运行' if status.get("browserRunning") else '未运行') + '</span>'
    )
    cfg = core.config
    ai_form = (
        '<form method="post" action="/setup/ai?token=' + escape(quote(token, safe="")) + '">'
        '<label>接管方式</label><select name="takeover_mode">'
        '<option value="auto"' + (' selected' if cfg.get("takeover_mode", "auto") == "auto" else '') + '>自动：有剧本人格走桥，没有则 HDSI</option>'
        '<option value="hdsi"' + (' selected' if cfg.get("takeover_mode") == "hdsi" else '') + '>始终 HDSI：不生成桥回复</option>'
        '<option value="bridge"' + (' selected' if cfg.get("takeover_mode") == "bridge" else '') + '>始终桥：不填人格也可用通用人设</option>'
        '</select>'
        '<label><input type="checkbox" name="autonomy_enabled" value="1" ' +
        ('checked' if cfg.get("autonomy_enabled") else '') + '> 开启自主接管</label>'
        '<input name="api_base" placeholder="模型接口地址，例如 https://api.openai.com/v1" value="' +
        escape(str(cfg.get("api_base") or "")) + '">'
        '<input name="model" placeholder="模型名称" value="' + escape(str(cfg.get("model") or "")) + '">'
        '<input name="api_key" type="password" placeholder="API Key（留空保持已保存的值）">'
        '<div class="muted">API Key：' + ('已设置' if cfg.get("api_key") else '未设置') + '</div>'
        '<label>人格（给自主接管用的系统提示）</label>'
        '<textarea name="persona" placeholder="例如：你是……">' + escape(str(cfg.get("koishi_autonomy_persona") or cfg.get("system_prompt") or "")) + '</textarea>'
        '<label>剧本 / 当前剧情</label>'
        '<textarea name="script" placeholder="当前故事、关系、正在进行的事">' + escape(str(cfg.get("koishi_autonomy_script") or "")) + '</textarea>'
        '<label><input type="checkbox" name="koishi_autonomy_browse" value="1" ' +
        ('checked' if cfg.get("koishi_autonomy_browse") else '') + '> 每轮先实际刷一条视频，再决定是否发言/评论</label>'
        '<label><input type="checkbox" name="group_persona_reply" value="1" ' +
        ('checked' if cfg.get("group_persona_reply", True) else '') + '> 抖音群聊也按此人格/剧本自动回复</label>'
        '<div class="muted">未填写人格/剧本时：自动模式把群聊交给 HDSI；选“始终桥”会用通用人设回复。填写后由桥用同一人格/剧本和模型回复，独立于“开启自主接管”。</div>'
        '<label><input type="checkbox" name="group_persona_require_mention" value="1" ' +
        ('checked' if cfg.get("group_persona_require_mention") else '') + '> 群聊仅在 @ 机器人 时回复</label>'
        '<label><input type="checkbox" name="allow_public_comments" value="1" ' +
        ('checked' if cfg.get("allow_public_comments") else '') + '> 允许 AI 自主发表公开评论（风险自负）</label>'
        '<input name="autonomy_interval_minutes" type="number" min="1" max="1440" value="' +
        escape(str(cfg.get("autonomy_interval_minutes") or 30)) + '">'
        '<button>保存 AI 设置</button></form>'
    )
    def env_item(label: str, value: str, link: str = "") -> str:
        body = ('<a href="' + escape(link) + '">' + escape(value) + '</a>') if link else escape(value)
        return '<div class="env-item"><div class="label">' + escape(label) + '</div><div class="value">' + body + '</div></div>'

    setup_url = "/setup?token=" + quote(token, safe="")
    env_grid = (
        '<div class="env-grid">'
        + env_item("系统", str(status.get("platform") or "") + " · Python " + str(status.get("python") or ""))
        + env_item("端口", str(status.get("port") or ""))
        + env_item("引擎目录", str(status.get("engineDir") or "未指定"))
        + env_item("数据目录", str(status.get("dataDir") or ""))
        + env_item("设置页", setup_url, setup_url)
        + env_item("访问令牌", str(token))
        + '</div>'
    )
    diy_form = (
        '<form method="post" action="/setup/diy?token=' + escape(quote(token, safe="")) + '">'
        '<label>轮询间隔（秒）</label><input name="poll_seconds" type="number" min="1" max="30" value="' +
        escape(str(cfg.get("poll_seconds") or 4)) + '">'
        '<label><input type="checkbox" name="koishi_autonomy_browse" value="1" ' +
        ('checked' if cfg.get("koishi_autonomy_browse") else '') + '> 自主接管每轮先刷一条视频</label>'
        '<label><input type="checkbox" name="group_persona_require_mention" value="1" ' +
        ('checked' if cfg.get("group_persona_require_mention") else '') + '> 群聊仅在 @ 机器人 时回复（也可在 AI 卡片改）</label>'
        '<button>保存节奏设置</button></form>'
    )
    browser_form = (
        '<form method="post" action="/setup/browser?token=' + escape(quote(token, safe="")) + '">'
        '<label><input type="checkbox" name="browser_lite" value="1" ' +
        ('checked' if cfg.get("browser_lite", True) else '') + '> 低内存模式（推荐）</label>'
        '<label><input type="checkbox" name="browser_headless" value="1" ' +
        ('checked' if cfg.get("browser_headless") else '') + '> 扫码登录后无窗口运行（更省内存，首次登录不要勾）</label>'
        '<label>窗口宽度</label><input name="browser_window_width" type="number" min="640" max="1600" value="' +
        escape(str(cfg.get("browser_window_width") or 960)) + '">'
        '<label>窗口高度</label><input name="browser_window_height" type="number" min="480" max="1200" value="' +
        escape(str(cfg.get("browser_window_height") or 720)) + '">'
        '<label>浏览器程序（可选）</label><input name="browser_executable" placeholder="留空自动 Edge/Chrome" value="' +
        escape(str(cfg.get("browser_executable") or "")) + '">'
        '<button>保存浏览器设置</button></form>'
    )
    peers_html = []
    for key, item in core.peers.items():
        kind = "群聊" if str(item.get("conversation_type") or "private") == "group" else "私聊"
        badge_class = "badge group" if kind == "群聊" else "badge"
        peers_html.append(
            '<div class="peer-row"><span class="' + badge_class + '">' + kind + '</span>'
            '<strong>' + escape(str(item.get("name") or "未命名")) + '</strong>'
            '<span class="muted">' + escape(str(key)[:12]) + '</span>'
            '<div class="peer-actions">'
            '<form method="post" action="/setup/switch?token=' + escape(quote(token, safe="")) + '">'
            '<input type="hidden" name="peer_key" value="' + escape(key) + '"><button class="small">切换</button></form>'
            '<form method="post" action="/setup/unbind?token=' + escape(quote(token, safe="")) + '">'
            '<input type="hidden" name="peer_key" value="' + escape(key) + '"><button class="small danger">取消绑定</button></form>'
            '</div></div>'
        )
    peers_html = "".join(peers_html) or '<p class="muted">还没有绑定会话。</p>'
    share_peer = str(cfg.get("auto_activity_share_peer") or "")
    share_options = ['<option value="">不分享</option>']
    for key, item in core.peers.items():
        label = str(item.get("name") or key)
        kind = "群聊" if str(item.get("conversation_type") or "") == "group" else "私聊"
        selected = " selected" if key == share_peer else ""
        share_options.append(
            '<option value="' + escape(key) + '"' + selected + ">[" + kind + "] " + escape(label) + "</option>"
        )
    activity_form = (
        '<form method="post" action="/setup/activity?token=' + escape(quote(token, safe="")) + '">'
        '<label><input type="checkbox" name="auto_activity_enabled" value="1" ' +
        ('checked' if cfg.get("auto_activity_enabled") else '') + '> 自动刷视频，AI 判断是否评论或分享</label>'
        '<label>刷视频间隔（分钟）</label><input name="auto_activity_interval_minutes" type="number" min="1" max="1440" value="' +
        escape(str(cfg.get("auto_activity_interval_minutes") or 60)) + '">'
        '<label><input type="checkbox" name="auto_activity_comment" value="1" ' +
        ('checked' if cfg.get("auto_activity_comment") else '') + '> 允许 AI 自动发公开评论</label>'
        '<label>分享给哪个会话</label><select name="auto_activity_share_peer">' + "".join(share_options) + '</select>'
        '<label><input type="checkbox" name="read_shared_video" value="1" ' +
        ('checked' if cfg.get("read_shared_video", True) else '') + '> 收到分享视频时先读完整画面/转写再处理</label>'
        '<label><input type="checkbox" name="watch_creator_enabled" value="1" ' +
        ('checked' if cfg.get("watch_creator_enabled") else '') + '> 监控关注博主的更新作品</label>'
        '<label>博主主页链接</label><input name="watch_creator_url" placeholder="https://www.douyin.com/user/..." value="' +
        escape(str(cfg.get("watch_creator_url") or "")) + '">'
        '<label>检查间隔（分钟）</label><input name="watch_creator_interval_minutes" type="number" min="1" max="1440" value="' +
        escape(str(cfg.get("watch_creator_interval_minutes") or 30)) + '">'
        '<label><input type="checkbox" name="watch_creator_comment" value="1" ' +
        ('checked' if cfg.get("watch_creator_comment") else '') + '> 博主更新时允许 AI 自动评论</label>'
        '<button>保存自动活动设置</button></form>'
    )
    return (SETUP_HTML
            .replace("__TOKEN_QUERY__", escape(quote(token, safe="")))
            .replace("__TOKEN_RAW__", escape(token))
            .replace("__AI_FORM__", ai_form)
            .replace("__ACTIVITY_FORM__", activity_form)
            .replace("__PEERS_HTML__", peers_html)
            .replace("__BROWSER_FORM__", browser_form)
            .replace("__DIY_FORM__", diy_form)
            .replace("__ENV_GRID__", env_grid)
            .replace("__MESSAGE__", banner)
            .replace("__HERO_PILLS__", hero_pills)
            .replace("__STATUS_CLASS__", status_class)
            .replace("__STATUS_TEXT__", escape(text.strip())))

CONVERSATIONS_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>可绑定会话 · 抖音</title>
<style>
:root{color-scheme:light}body{font-family:system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;max-width:980px;margin:28px auto;padding:0 20px 40px;background:#f4f7fb;color:#17212b}
.hero{background:linear-gradient(135deg,#0f172a,#1e3a8a 60%,#0369a1);color:#fff;border-radius:18px;padding:20px 22px;box-shadow:0 14px 34px rgba(15,23,42,.16)}
.hero h1{margin:0 0 6px;font-size:22px}.hero p{margin:0;color:#cbd5e1;font-size:13px}
.card{background:#fff;border:1px solid #e3e8ef;border-radius:14px;padding:14px 16px;margin:12px 0;box-shadow:0 4px 16px rgba(15,23,42,.04)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:10px 0;border-bottom:1px solid #eef1f4}.row:last-child{border-bottom:0}
.badge{padding:3px 9px;border-radius:999px;background:#eef5ff;color:#0b63ce;font-size:12px;font-weight:600}.badge.group{background:#fff4e5;color:#a85800}.badge.bound{background:#ecfdf5;color:#15803d}
button{padding:8px 12px;border:1px solid #e3e8ef;border-radius:9px;background:#fff;cursor:pointer}button.primary{background:#2563eb;color:#fff;border-color:#2563eb}
.muted{color:#6b7684;font-size:12px}.err{color:#dc2626}.ok{color:#15803d}
a{color:#2563eb;text-decoration:none}
</style></head><body>
<div class="hero"><h1>可绑定会话</h1><p>从抖音消息列表读取。同名会话优先用会话 ID 绑定；绑定后回到设置页开始监听。</p></div>
__MESSAGE__
<div class="row"><a href="/setup?token=__TOKEN_QUERY__">← 返回设置页</a><a href="/setup/conversations?token=__TOKEN_QUERY__">刷新列表</a></div>
<div class="card">__ROWS__</div>
</body></html>"""

def render_conversations(core: "BridgeCore", token: str, listed: dict, error: str = "") -> str:
    rows = [item for item in (listed.get("conversations") or []) if isinstance(item, dict)]
    bound_keys = {str(item.get("key") or "") for item in core.peers.values()}
    html_rows = []
    for item in rows:
        raw_type = str(item.get("conversation_type") or item.get("type") or "1")
        kind = "群聊" if raw_type in ("2", "group") else "私聊"
        name = str(item.get("name") or "未命名会话")
        cid = str(item.get("conversation_id") or "").strip()
        key = str(item.get("key") or "").strip()
        already = bool(key and key in bound_keys)
        query = cid or name
        badge = f'<span class="badge {"group" if kind == "群聊" else ""}">{kind}</span>'
        status = '<span class="badge bound">已绑定</span>' if already else ''
        action = (
            '<span class="muted">已绑定，无需重复</span>' if already else
            '<form method="post" action="/setup/bind-match?token=' + escape(quote(token, safe="")) + '">'
            '<input type="hidden" name="query" value="' + escape(query) + '"><button class="primary">绑定这个会话</button></form>'
        )
        meta = ' · ID ' + escape(cid) if cid else ''
        link = str(item.get("link") or "").strip()
        safe_link = link if link.startswith("https://") and (".douyin.com" in link or link.startswith("https://douyin.com")) else ""
        link_html = ' · <a href="' + escape(safe_link) + '" target="_blank" rel="noreferrer">主页</a>' if safe_link else ''
        html_rows.append(
            '<div class="row">' + badge + '<strong>' + escape(name) + '</strong>' + status +
            '<span class="muted">' + escape(key[:12]) + meta + link_html + '</span>' +
            '<div style="margin-left:auto">' + action + '</div></div>'
        )
    if not html_rows:
        html_rows.append('<p class="muted">没有读到会话。请先在抖音窗口打开“消息”页并保持窗口打开。</p>')
    banner = ('<div class="card err">' + escape(error) + '</div>') if error else ''
    return (CONVERSATIONS_HTML
            .replace("__TOKEN_QUERY__", escape(quote(token, safe="")))
            .replace("__MESSAGE__", banner)
            .replace("__ROWS__", "".join(html_rows)))

async def read_form(request: Any) -> dict:
    """读取 URL 编码表单，不依赖 python-multipart。

    设置页只提交 application/x-www-form-urlencoded；FastAPI 的 request.form()
    在缺少 python-multipart 时会直接报错，这里自己解析以避免该依赖。
    真遇到 multipart 才回退到 Starlette 的表单解析。
    """
    ctype = str(request.headers.get("content-type") or "").lower()
    if "application/x-www-form-urlencoded" in ctype or not ctype:
        body = await request.body()
        parsed = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
        return {key: values[-1] if values else "" for key, values in parsed.items()}
    return await request.form()


def create_app(core: BridgeCore, token: str):
    from fastapi import FastAPI, Request
    from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

    @asynccontextmanager
    async def lifespan(app):
        await core.start()
        try:
            yield
        finally:
            await core.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def ok(data: Any):
        return {"ok": True, "data": data}

    def fail(error: BridgeError):
        return JSONResponse(
            {"ok": False, "error": {"code": error.code, "message": error.message}},
            status_code=error.status,
        )

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = request.client.host if request.client else ""
        if host not in ("127.0.0.1", "::1", "localhost"):
            return JSONResponse({"ok": False, "error": {"code": "local-only", "message": "只允许本机访问。"}}, status_code=403)
        if request.url.path == "/favicon.ico":
            return await call_next(request)
        if request.url.path in ("/setup", "/setup/control", "/setup/bind-match", "/setup/explore", "/setup/comment", "/setup/reply", "/setup/ai", "/setup/activity", "/setup/browser", "/setup/unbind", "/setup/switch", "/setup/conversations", "/setup/diy") and secrets.compare_digest(request.query_params.get("token", ""), token):
            return await call_next(request)
        header = request.headers.get("authorization", "")
        if not secrets.compare_digest(header, f"Bearer {token}"):
            return JSONResponse({"ok": False, "error": {"code": "unauthorized", "message": "令牌无效。"}}, status_code=401)
        return await call_next(request)

    @app.exception_handler(BridgeError)
    async def bridge_error(_request: Request, exc: BridgeError):
        return fail(exc)

    @app.exception_handler(Exception)
    async def unexpected(_request: Request, exc: Exception):
        # mimi_douyin 的 BrowserError（未绑定、白名单、页面未就绪……）属于可恢复的
        # 业务拒绝，映射成 409；其它异常按 500 上报，不把 traceback 暴露给客户端。
        browser_error = type(exc).__name__ == "BrowserError"
        return JSONResponse(
            {"ok": False, "error": {
                "code": "browser" if browser_error else "internal",
                "message": str(exc)[:300] or type(exc).__name__,
            }},
            status_code=409 if browser_error else 500,
        )

    @app.get("/favicon.ico")
    async def favicon():
        return Response(status_code=204)

    @app.get("/setup", response_class=HTMLResponse)
    async def setup_page(message: str = "", error: str = ""):
        return HTMLResponse(render_setup(core, token, message, error))

    @app.post("/setup/control")
    async def setup_control(request: Request):
        action = request.query_params.get("action", "")
        try:
            await core.control(action)
        except Exception as exc:
            return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)
        action_label = {
            "open": "抖音窗口已打开",
            "bind": "已绑定当前会话",
            "start": "已开始监听",
            "pause": "已暂停监听",
        }.get(action, "操作完成")
        return RedirectResponse(
            f"/setup?token={quote(token)}&message={quote(action_label, safe='')}",
            status_code=303,
        )

    @app.post("/setup/bind-match")
    async def setup_bind_match(request: Request):
        form = await read_form(request)
        query = str(form.get("query") or "").strip()
        try:
            result = await core.bind_match(query)
            name = str((result.get("peer") or {}).get("name") or query)
            return RedirectResponse(
                f"/setup?token={quote(token)}&message={quote('已绑定：' + name, safe='')}",
                status_code=303,
            )
        except Exception as exc:
            return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)

    @app.post("/setup/explore")
    async def setup_explore(request: Request):
        form = await read_form(request)
        url = str(form.get("url") or "").strip()
        try:
            result = await core.explore(url)
            record = result.get("record") if isinstance(result, dict) else None
            source = result.get("source") if isinstance(result, dict) else result
            label = "已刷到"
            if isinstance(record, dict):
                label = f"已观看作品 {record.get('post_id', '')}"
                desc = str(record.get("url") or "")
                transcript = record.get("transcript")
                if transcript:
                    desc += "\n" + str(transcript)[:300]
            else:
                src = source if isinstance(source, dict) else {}
                label = f"已读取作品 {src.get('post_id', '')}"
                desc = str(src.get("description") or src.get("source") or "")
            return RedirectResponse(
                f"/setup?token={quote(token)}&message={quote(label + '：' + desc[:400], safe='')}",
                status_code=303,
            )
        except Exception as exc:
            return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)

    @app.post("/setup/comment")
    async def setup_comment(request: Request):
        form = await read_form(request)
        url = str(form.get("url") or "").strip()
        text = str(form.get("text") or "").strip()
        try:
            receipt = await core.comment(url, text)
            state = str(receipt.get("state") or "unknown")
            label = {"sent": "评论已提交", "failed": "评论被拒绝", "unknown": "评论结果未知，不自动重发"}.get(state, "评论结果：" + state)
            return RedirectResponse(
                f"/setup?token={quote(token)}&message={quote(label + ' comment_id=' + str(receipt.get('comment_id') or ''), safe='')}",
                status_code=303,
            )
        except Exception as exc:
            return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)

    @app.post("/setup/reply")
    async def setup_reply(request: Request):
        form = await read_form(request)
        try:
            receipt = await core.reply_comment(
                str(form.get("url") or ""), str(form.get("target") or ""), str(form.get("text") or ""),
            )
            state = str(receipt.get("state") or "unknown")
            label = {"sent": "嵌套回复已提交", "failed": "嵌套回复被拒绝", "unknown": "嵌套回复结果未知，不自动重发"}.get(state, "嵌套回复：" + state)
            return RedirectResponse(
                f"/setup?token={quote(token)}&message={quote(label + ' comment_id=' + str(receipt.get('comment_id') or ''), safe='')}",
                status_code=303,
            )
        except Exception as exc:
            return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)

    @app.post("/setup/ai")
    async def setup_ai(request: Request):
        form = await read_form(request)
        cfg = core.config
        for key, form_key in (("api_base", "api_base"), ("model", "model"), ("koishi_autonomy_persona", "persona"),
                              ("koishi_autonomy_script", "script")):
            if form_key in form:
                cfg[key] = str(form.get(form_key) or "").strip()
        api_key = str(form.get("api_key") or "").strip()
        if api_key:
            cfg["api_key"] = api_key
        cfg["takeover_mode"] = str(form.get("takeover_mode") or "auto").strip().lower()
        if cfg["takeover_mode"] not in ("auto", "hdsi", "bridge"):
            cfg["takeover_mode"] = "auto"
        cfg["autonomy_enabled"] = bool(form.get("autonomy_enabled"))
        cfg["koishi_autonomy_browse"] = bool(form.get("koishi_autonomy_browse"))
        cfg["group_persona_reply"] = bool(form.get("group_persona_reply"))
        cfg["group_persona_require_mention"] = bool(form.get("group_persona_require_mention"))
        cfg["allow_public_comments"] = bool(form.get("allow_public_comments"))
        try:
            cfg["autonomy_interval_minutes"] = max(1, min(1440, int(form.get("autonomy_interval_minutes") or 30)))
        except (TypeError, ValueError):
            cfg["autonomy_interval_minutes"] = 30
        if hasattr(cfg, "save_config"):
            cfg.save_config()
        return RedirectResponse(
            f"/setup?token={quote(token)}&message={quote('AI 自主接管设置已保存', safe='')}",
            status_code=303,
        )

    @app.post("/setup/activity")
    async def setup_activity(request: Request):
        form = await read_form(request)
        cfg = core.config
        cfg["auto_activity_enabled"] = bool(form.get("auto_activity_enabled"))
        cfg["auto_activity_comment"] = bool(form.get("auto_activity_comment"))
        cfg["read_shared_video"] = bool(form.get("read_shared_video"))
        cfg["watch_creator_enabled"] = bool(form.get("watch_creator_enabled"))
        cfg["watch_creator_comment"] = bool(form.get("watch_creator_comment"))
        share_peer = str(form.get("auto_activity_share_peer") or "").strip()
        if share_peer and share_peer not in core.peers:
            return HTMLResponse(render_setup(core, token, error="分享目标不在已绑定会话里，请先绑定。"), status_code=409)
        cfg["auto_activity_share_peer"] = share_peer
        creator_url = str(form.get("watch_creator_url") or "").strip()
        if creator_url:
            try:
                core._valid_creator_url(creator_url)
            except Exception as exc:
                return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)
        cfg["watch_creator_url"] = creator_url
        for key, form_key, default in (
            ("auto_activity_interval_minutes", "auto_activity_interval_minutes", 60),
            ("watch_creator_interval_minutes", "watch_creator_interval_minutes", 30),
        ):
            try:
                cfg[key] = max(1, min(1440, int(form.get(form_key) or default)))
            except (TypeError, ValueError):
                cfg[key] = default
        if hasattr(cfg, "save_config"):
            cfg.save_config()
        return RedirectResponse(
            f"/setup?token={quote(token)}&message={quote('自动活动设置已保存', safe='')}",
            status_code=303,
        )

    @app.post("/setup/unbind")
    async def setup_unbind(request: Request):
        form = await read_form(request)
        key = str(form.get("peer_key") or "").strip()
        try:
            result = await core.unbind(key)
            name = str((result.get("removed") or {}).get("name") or key)[:40]
            return RedirectResponse(
                f"/setup?token={quote(token)}&message={quote('已取消绑定：' + name, safe='')}",
                status_code=303,
            )
        except Exception as exc:
            return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)

    @app.post("/setup/switch")
    async def setup_switch(request: Request):
        form = await read_form(request)
        key = str(form.get("peer_key") or "").strip()
        try:
            await core.switch_peer(key)
            return RedirectResponse(
                f"/setup?token={quote(token)}&message={quote('已切换当前会话', safe='')}",
                status_code=303,
            )
        except Exception as exc:
            return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)

    @app.get("/setup/conversations")
    async def setup_conversations():
        try:
            listed = await core.conversations()
            return HTMLResponse(render_conversations(core, token, listed))
        except Exception as exc:
            return HTMLResponse(render_conversations(core, token, {}, error=str(exc)), status_code=409)

    @app.post("/setup/diy")
    async def setup_diy(request: Request):
        form = await read_form(request)
        try:
            cfg = core.config
            cfg["poll_seconds"] = max(1.0, min(30.0, float(form.get("poll_seconds") or 4)))
            cfg["koishi_autonomy_browse"] = bool(form.get("koishi_autonomy_browse"))
            cfg["group_persona_require_mention"] = bool(form.get("group_persona_require_mention"))
            core._ledger_put("koishi:config", cfg)
            return RedirectResponse(f"/setup?token={quote(token)}&message={quote('节奏设置已保存', safe='')}", status_code=303)
        except Exception as exc:
            return HTMLResponse(render_setup(core, token, error=str(exc)), status_code=409)

    @app.post("/setup/browser")
    async def setup_browser(request: Request):
        form = await read_form(request)
        cfg = core.config
        cfg["browser_lite"] = bool(form.get("browser_lite"))
        cfg["browser_headless"] = bool(form.get("browser_headless"))
        try:
            cfg["browser_window_width"] = max(640, min(1600, int(form.get("browser_window_width") or 960)))
            cfg["browser_window_height"] = max(480, min(1200, int(form.get("browser_window_height") or 720)))
        except (TypeError, ValueError):
            return HTMLResponse(render_setup(core, token, error="窗口尺寸应为数字。"), status_code=409)
        cfg["browser_executable"] = str(form.get("browser_executable") or "").strip()
        if hasattr(cfg, "save_config"):
            cfg.save_config()
        return RedirectResponse(
            f"/setup?token={quote(token)}&message={quote('浏览器设置已保存，重启桥后生效', safe='')}",
            status_code=303,
        )

    @app.post("/v1/reply")
    async def reply(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise BridgeError("bad-body", "请求体应为对象。")
        return ok(await core.reply_comment(str(body.get("url") or ""), str(body.get("target") or ""), str(body.get("text") or "")))

    @app.post("/v1/explore")
    async def explore(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise BridgeError("bad-body", "请求体应为对象。")
        return ok(await core.explore(str(body.get("url") or "")))

    @app.post("/v1/comment")
    async def comment(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise BridgeError("bad-body", "请求体应为对象。")
        return ok(await core.comment(str(body.get("url") or ""), str(body.get("text") or "")))

    @app.get("/v1/health")
    async def health():
        return ok({"alive": True})

    @app.get("/v1/conversations")
    async def conversations():
        return ok(await core.conversations())

    @app.post("/v1/bind-match")
    async def bind_match(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise BridgeError("bad-body", "请求体应为对象。")
        return ok(await core.bind_match(str(body.get("query") or "")))

    @app.post("/v1/unbind")
    async def unbind(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise BridgeError("bad-body", "请求体应为对象。")
        return ok(await core.unbind(str(body.get("peerKey") or body.get("key") or "")))

    @app.post("/v1/switch")
    async def switch_peer(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise BridgeError("bad-body", "请求体应为对象。")
        return ok(await core.switch_peer(str(body.get("peerKey") or body.get("key") or "")))

    @app.get("/v1/status")
    async def status():
        return ok(core.status())

    @app.get("/v1/inbox")
    async def inbox(after: int = 0, timeout: float = 20.0):
        return ok(await core.inbox(after, min(max(timeout, 0.0), 60.0)))

    @app.post("/v1/send")
    async def send(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise BridgeError("bad-body", "请求体应为对象。")
        return ok(await core.send(body.get("peerKey", ""), body.get("text", "")))

    @app.post("/v1/control")
    async def control(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise BridgeError("bad-body", "请求体应为对象。")
        return ok(await core.control(str(body.get("action") or "")))

    return app


def _port_in_use(host: str, port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.6)
        try:
            return probe.connect_ex((host, port)) == 0
        except OSError:
            return False


def _safe_open(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="抖音私信 → Koishi 伴生桥")
    parser.add_argument("--engine", default=os.environ.get("MIMI_DOUYIN_PATH", ""),
                        help="mimi_douyin 源码目录（astrbot_plugin_douyin_dm 仓库根目录）")
    parser.add_argument("--data-dir", default="./douyin-data", help="桥数据目录（不要与 AstrBot 插件共用）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--token", default=os.environ.get("DOUYIN_BRIDGE_TOKEN", ""))
    parser.add_argument("--poll-seconds", type=float, default=0.0, help="覆盖轮询间隔，0 表示沿用配置")
    parser.add_argument("--install-deps", action="store_true",
                        help="安装/修复 Playwright 与浏览器依赖，打印体检结果后退出")
    parser.add_argument("--setup", action="store_true", help="启动后自动打开本机设置页")
    parser.add_argument("--diagnose", action="store_true", help="只打印依赖体检结果后退出")
    args = parser.parse_args(argv)

    Settings, DouyinService = build_engine(args.engine)
    if args.engine:
        try:
            from engine_patch.patch import patch_engine
            patch_state = patch_engine(Path(args.engine))
            if patch_state == "engine-patch-applied":
                print("引擎补丁已应用（嵌套回复/博主主页）。", flush=True)
            elif str(patch_state).startswith("engine-patch-skipped"):
                print("引擎补丁未应用：已启动，但嵌套回复/博主主页监控暂不可用。", flush=True)
        except Exception as exc:
            print("嵌套回复补丁未加载（不影响启动）：" + str(exc), flush=True)
    data_dir = Path(args.data_dir).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(data_dir)
    if args.poll_seconds > 0:
        settings["poll_seconds"] = args.poll_seconds
    # Linux 服务器/容器通常没有 DISPLAY：有窗口模式会直接启动失败，这里自动降级。
    if os.name != "nt" and sys.platform != "darwin" and not os.environ.get("DISPLAY"):
        if not bool(settings.get("browser_headless", False)):
            try:
                settings["browser_headless"] = True
                print("未检测到图形界面（DISPLAY 为空），已切换为无窗口运行。", flush=True)
            except Exception:
                pass
    service = DouyinService(settings)

    if args.install_deps or args.diagnose:
        async def prepare() -> dict:
            runtime = service.runtime
            if args.install_deps:
                try:
                    await runtime.install("playwright")
                    print("Playwright 已安装到数据目录。")
                except Exception as exc:
                    print(f"Playwright 安装失败：{exc}")
                    raise SystemExit(1)
                browser = runtime.system_browser()
                if browser["ready"]:
                    print(f"使用系统浏览器：{browser.get('path') or browser.get('executable')}")
                else:
                    print("未找到系统浏览器，下载 Playwright Chromium（约 150MB）……")
                    try:
                        await runtime.install("chromium")
                    except Exception as exc:
                        print(f"Chromium 安装失败：{exc}")
                        raise SystemExit(1)
            return await runtime.diagnose()

        health = asyncio.run(prepare())
        print(json.dumps(health, ensure_ascii=False, indent=2))
        return 0 if health.get("browser_ready") else 2

    if _port_in_use(args.host, args.port):
        print(f"端口 {args.port} 已被占用：可能已经有一个桥在运行。", flush=True)
        print("  1) 直接用已运行的那个桥的设置页；或", flush=True)
        print(f"  2) 换端口启动：--port {args.port + 1}", flush=True)
        return 2

    token = load_or_create_token(data_dir, args.token)
    core = BridgeCore(service, settings)
    core.engine_dir = str(Path(args.engine).expanduser().resolve()) if args.engine else ""
    core.data_dir = str(data_dir)
    core.port = args.port
    app = create_app(core, token)

    setup_url = f"http://127.0.0.1:{args.port}/setup?token={quote(token)}"
    if args.setup:
        print(f"设置页面：{setup_url}")
        if os.name == "nt" or sys.platform == "darwin" or os.environ.get("DISPLAY"):
            threading.Timer(1.2, lambda: _safe_open(setup_url)).start()
        else:
            print("当前环境没有图形界面，请手动在浏览器打开上面的设置页面。", flush=True)

    print("抖音私信伴生桥已启动")
    print(f"  地址：http://{args.host}:{args.port}")
    print(f"  令牌文件：{data_dir / 'bridge-token'}")
    print(f"  设置页面：{setup_url}")
    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
