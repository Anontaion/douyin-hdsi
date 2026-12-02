"""桥核心逻辑自测（不依赖 Playwright / FastAPI / 真实抖音）。

运行：python3 -m unittest discover -s tests -v
"""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import koishi_bridge as kb


class FakeProcess:
    returncode = None


class FakeBrowser:
    def __init__(self):
        self.process = FakeProcess()
        self.snapshot_calls = 0
        self.send_calls = []
        self.send_result = {"state": "sent", "receipt": "ok"}

    async def call(self, action, args=None, timeout=30):
        if action == "snapshot":
            self.snapshot_calls += 1
            return self.snapshot
        if action == "send":
            self.send_calls.append(dict(args or {}))
            return dict(self.send_result)
        if action == "conversations":
            return {"conversations": [{"name": "小林", "conversation_id": "cid-1", "conversation_type": "private"}]}
        if action == "select_conversation":
            return {"selected": True}
        if action == "browse":
            return {"state": "ok", "post_id": "1234567890123", "description": "测试作品"}
        if action == "comment":
            return {"state": "sent", "post_id": "1234567890123", "comment_id": "c1"}
        if action == "reply_comment":
            return {"state": "sent", "post_id": "1234567890123", "comment_id": "c2"}
        raise AssertionError(action)

    snapshot = {
        "ready": True,
        "direction_proven": True,
        "peer": {"key": "peer-a", "name": "小林", "conversation_type": "private", "self_user_id": "10086"},
        "items": [],
    }


class FakeLedger:
    def __init__(self):
        self.state = {}
        self.fresh = []
        self.primed = False
        self.outbox_calls = 0

    def get(self, key, default=None):
        return self.state.get(key, default)

    def put(self, key, value):
        self.state[key] = value

    def observe(self, peer_key, items, prime=False):
        if prime:
            self.primed = True
            return []
        fresh, self.fresh = self.fresh, []
        return fresh

    def outbox(self, job_id, text):
        self.outbox_calls += 1
        return "outbox:" + job_id

    def job(self, job_id, state, details=None):
        self.state["job:" + job_id] = state


class FakeContext:
    def __init__(self, completion='{"action":"message","peerKey":"peer-a","text":"自主发言"}'):
        self.completion = completion
        self.calls = []

    async def llm_generate(self, **kwargs):
        self.calls.append(kwargs)
        return type("Reply", (), {"completion_text": self.completion})()


class FakeService:
    def __init__(self):
        self.config = {"poll_seconds": 4}
        self.context = FakeContext()
        self.browser = FakeBrowser()
        self.ledger = FakeLedger()
        self.binding = {"peer": {"key": "peer-a"}}
        self.action_lock = asyncio.Lock()
        self.opened = 0

    async def open_browser(self):
        self.opened += 1
        return {"open": True}

    def check_peer(self, snapshot):
        if not snapshot.get("ready") or not snapshot.get("direction_proven"):
            raise kb.BridgeError("not-ready", "未确认收发方向")

    async def control(self, action):
        if action == "bind":
            return {"bound": True, "peer": self.browser.snapshot["peer"]}
        raise kb.BridgeError("unknown-action", action)

    async def close(self):
        pass


def run(coro):
    return asyncio.run(coro)


class BridgeCoreTest(unittest.TestCase):
    def make(self):
        service = FakeService()
        core = kb.BridgeCore(service, service.config, logger=lambda _m: None)
        core.listening = True
        return core, service

    def test_prime_then_publish(self):
        core, service = self.make()

        async def scenario():
            await core.start()
            await core._poll_once()  # 第一次：prime，不应产出历史消息
            self.assertEqual(len(core.items), 0)
            self.assertEqual(core.account_id, "10086")
            service.ledger.fresh = [{
                "key": "m1", "native_id": "1", "sender": "peer",
                "text": "在吗", "links": [], "images": [], "kind": "text",
            }]
            await core._poll_once()
            self.assertEqual(len(core.items), 1)
            record = core.items[0]
            self.assertEqual(record["text"], "在吗")
            self.assertEqual(record["peerKey"], "peer-a")
            self.assertEqual(record["seq"], 1)
            await core.close()

        run(scenario())

    def test_inbox_cursor_semantics(self):
        core, _service = self.make()

        async def scenario():
            await core.start()
            await core._poll_once()
            await core._publish({"key": "peer-a", "name": "小林"}, {"key": "m1", "text": "第一句", "kind": "text"})
            await core._publish({"key": "peer-a", "name": "小林"}, {"key": "m2", "text": "第二句", "kind": "text"})
            now = await core.inbox(0, 0)
            self.assertEqual(now["items"], [], "after=0 只订阅“现在”，不回放历史")
            res = await core.inbox(1, 0)
            self.assertEqual([item["text"] for item in res["items"]], ["第二句"])
            self.assertEqual(res["next"], 2)
            await core.close()

        run(scenario())

    def test_send_and_unknown_dedupe(self):
        core, service = self.make()

        async def scenario():
            await core.start()
            await core._poll_once()
            result = await core.send("peer-a", "收到")
            self.assertEqual(result["state"], "sent")
            self.assertEqual(len(service.browser.send_calls), 1)

            service.browser.send_result = {"state": "unknown", "receipt": "timeout"}
            first = await core.send("peer-a", "这条结果未知")
            self.assertEqual(first["state"], "unknown")
            calls = len(service.browser.send_calls)
            second = await core.send("peer-a", "这条结果未知")
            self.assertEqual(second["state"], "unknown")
            self.assertTrue(second["deduped"])
            self.assertEqual(len(service.browser.send_calls), calls, "未知结果不应重复点击发送")
            await core.close()

        run(scenario())

    def test_too_long_and_not_listening(self):
        core, _service = self.make()

        async def scenario():
            await core.start()
            with self.assertRaises(kb.BridgeError) as ctx:
                await core.send("peer-a", "字" * 2001)
            self.assertEqual(ctx.exception.code, "text-too-long")
            core.listening = False
            with self.assertRaises(kb.BridgeError) as ctx:
                await core.send("peer-a", "你好")
            self.assertEqual(ctx.exception.code, "not-listening")
            await core.close()

        run(scenario())


    def test_first_message_in_empty_chat(self):
        core, service = self.make()

        async def scenario():
            await core.start()
            await core._poll_once()  # 空会话建立基线
            self.assertEqual(len(core.items), 0)
            service.browser.snapshot = {**service.browser.snapshot, "items": [
                {"key": "first", "fingerprint": "f1", "native_id": "1", "sender": "peer", "text": "第一次说话", "kind": "text"},
            ]}
            # 假 ledger 不实现 overlap，必然返回 []；桥的空会话兜底应补出这一条
            await core._poll_once()
            self.assertEqual([item["text"] for item in core.items], ["第一次说话"])
            await core.close()

        run(scenario())

    def test_group_supported(self):
        core, service = self.make()

        async def scenario():
            service.browser.snapshot = {**service.browser.snapshot,
                                        "peer": {**service.browser.snapshot["peer"], "conversation_type": "group"}}
            await core.start()
            await core.control("start")
            await core._poll_once()
            self.assertEqual(core.status()["peers"][0]["type"], "group")
            await core.close()

        run(scenario())

    def test_bind_match_by_name(self):
        core, service = self.make()

        async def scenario():
            await core.start()
            result = await core.bind_match("小林")
            self.assertTrue(result["bound"])
            self.assertEqual(result["peer"]["key"], "peer-a")
            await core.close()

        run(scenario())

    def test_unbind_last_peer_stops_listening(self):
        core, service = self.make()

        async def scenario():
            await core.start()
            core._remember_peer({"key": "peer-a", "name": "小林", "conversation_type": "private"})
            self.assertIn("peer-a", core.peers)
            result = await core.unbind("peer-a")
            self.assertEqual(core.peers, {})
            self.assertFalse(core.listening)
            self.assertEqual(result["status"]["state"], "paused")
            await core.close()

        run(scenario())

    def test_takeover_modes(self):
        core, service = self.make()
        service.config.update({
            "group_persona_reply": True, "api_base": "http://model", "model": "m",
            "takeover_mode": "auto",
        })
        self.assertFalse(core._group_ai_enabled(), "无人格/剧本时 auto 应交给 HDSI")
        service.config["takeover_mode"] = "bridge"
        self.assertTrue(core._group_ai_enabled(), "始终桥模式允许通用人设")
        service.config["takeover_mode"] = "hdsi"
        self.assertFalse(core._group_ai_enabled(), "始终 HDSI 不应由桥接管")

    def test_group_ai_falls_back_without_persona_or_script(self):
        service = FakeService()
        service.config.update({"api_base": "http://127.0.0.1:9999/v1", "model": "test-model"})
        core = kb.BridgeCore(service, service.config, logger=lambda _m: None)
        self.assertFalse(core.status()["groupAiEnabled"])
        service.config["koishi_autonomy_script"] = "只有剧本"
        self.assertTrue(core.status()["groupAiEnabled"])
        service.config.pop("koishi_autonomy_script")
        service.config["koishi_autonomy_persona"] = "只有人格"
        self.assertTrue(core.status()["groupAiEnabled"])

    def test_group_persona_reply_uses_configured_persona(self):
        service = FakeService()
        service.context = FakeContext("群里回一句")
        service.config.update({
            "group_persona_reply": True,
            "koishi_autonomy_persona": "群聊人格",
            "koishi_autonomy_script": "群聊剧本",
            "api_base": "http://127.0.0.1:9999/v1",
            "model": "test-model",
        })
        service.browser.snapshot = {**service.browser.snapshot,
                                    "peer": {**service.browser.snapshot["peer"],
                                             "conversation_type": "group", "name": "测试群"}}
        core = kb.BridgeCore(service, service.config, logger=lambda _m: None)

        async def scenario():
            await core.start()
            await core.control("start")
            await core._poll_once()  # prime
            service.ledger.fresh = [{
                "key": "g1", "native_id": "2", "sender": "peer", "sender_name": "小明",
                "text": "大家晚上好", "kind": "text",
            }]
            await core._poll_once()
            await asyncio.sleep(0.1)
            self.assertEqual(service.browser.send_calls[-1]["peer_key"], "peer-a")
            self.assertEqual(service.browser.send_calls[-1]["text"], "群里回一句")
            self.assertTrue(service.context.calls)
            self.assertIn("群聊人格", service.context.calls[-1]["contexts"][0]["content"])
            self.assertTrue(core.status()["groupAiEnabled"])
            await core.close()

        run(scenario())


if __name__ == "__main__":
    unittest.main()


class BridgeToolsTest(unittest.TestCase):
    def make(self):
        service = FakeService()
        core = kb.BridgeCore(service, service.config, logger=lambda _m: None)
        return core

    def test_explore_and_comment(self):
        core = self.make()
        async def scenario():
            result = await core.explore("https://www.douyin.com/video/1234567890123")
            self.assertEqual(result["post_id"], "1234567890123")
            receipt = await core.comment("https://www.douyin.com/video/1234567890123", "好看")
            self.assertEqual(receipt["state"], "sent")
            reply = await core.reply_comment("https://www.douyin.com/video/1234567890123", "原评论", "回复你")
            self.assertEqual(reply["comment_id"], "c2")
            with self.assertRaises(kb.BridgeError):
                await core.comment("https://example.com/video/1234567890123", "x")
        run(scenario())


class AutonomyTest(unittest.TestCase):
    def test_autonomy_tick_sends_once(self):
        service = FakeService()
        service.config.update({
            "autonomy_enabled": True,
            "autonomy_interval_minutes": 30,
            "koishi_autonomy_persona": "测试人格",
            "system_prompt": "系统提示",
        })
        core = kb.BridgeCore(service, service.config, logger=lambda _m: None)
        async def scenario():
            await core.control("start")
            await core._autonomy_tick()
            self.assertEqual(service.browser.send_calls[-1]["peer_key"], "peer-a")
            self.assertEqual(service.browser.send_calls[-1]["text"], "自主发言")
        run(scenario())
