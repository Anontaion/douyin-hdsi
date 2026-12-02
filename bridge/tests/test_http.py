"""HTTP 层测试：鉴权、状态、控制、收发路由。

运行：python3 -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import koishi_bridge as kb
from test_bridge import FakeService

try:
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi 未安装")
class BridgeHttpTest(unittest.TestCase):
    def setUp(self):
        self.service = FakeService()
        self.core = kb.BridgeCore(self.service, self.service.config, logger=lambda _m: None)
        self.app = kb.create_app(self.core, "secret-token")
        self.client = TestClient(self.app, client=("127.0.0.1", 12345))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)

    @property
    def auth(self):
        return {"authorization": "Bearer secret-token"}

    def test_auth_required(self):
        self.assertEqual(self.client.get("/favicon.ico").status_code, 204)
        self.assertEqual(self.client.get("/v1/health").status_code, 401)
        self.assertEqual(self.client.get("/v1/health", headers=self.auth).status_code, 200)

    def test_start_then_send(self):
        status = self.client.get("/v1/status", headers=self.auth).json()
        self.assertTrue(status["ok"])
        started = self.client.post("/v1/control", json={"action": "start"}, headers=self.auth).json()
        self.assertTrue(started["data"]["listening"])
        sent = self.client.post("/v1/send", json={"peerKey": "peer-a", "text": "你好"}, headers=self.auth).json()
        self.assertEqual(sent["data"]["state"], "sent")

    def test_inbox(self):
        self.client.post("/v1/control", json={"action": "start"}, headers=self.auth)
        self.client.portal.call(self.core._publish, {"key": "peer-a", "name": "小林"},
                                {"key": "m1", "text": "第一句", "kind": "text"})
        self.client.portal.call(self.core._publish, {"key": "peer-a", "name": "小林"},
                                {"key": "m2", "text": "第二句", "kind": "text"})
        empty = self.client.get("/v1/inbox?after=0&timeout=0", headers=self.auth).json()
        self.assertEqual(empty["data"]["items"], [], "after=0 只订阅“现在”")
        res = self.client.get("/v1/inbox?after=1&timeout=0", headers=self.auth).json()
        self.assertEqual([item["text"] for item in res["data"]["items"]], ["第二句"])
        self.assertEqual(res["data"]["next"], 2)

    def test_setup_page_token_gate(self):
        page = self.client.get("/setup?token=secret-token")
        self.assertEqual(page.status_code, 200)
        self.assertIn("抖音私信接入", page.text)
        self.assertEqual(self.client.get("/setup?token=wrong").status_code, 401)
        self.assertEqual(self.client.get("/setup").status_code, 401)

    def test_setup_tools(self):
        self.core._remember_peer({"key": "peer-a", "name": "小林", "conversation_type": "private"})
        page = self.client.get("/setup?token=secret-token")
        self.assertIn("/setup/explore", page.text)
        self.assertIn("/setup/comment", page.text)
        self.assertIn("/setup/reply", page.text)
        self.assertIn("/setup/ai", page.text)
        self.assertIn("/setup/unbind", page.text)
        self.assertIn("/setup/switch", page.text)
        self.assertIn("/setup/conversations", page.text)
        self.assertIn("/setup/diy", page.text)
        self.assertIn("高级自动化", page.text)
        self.assertNotIn('"inboxCalls"', page.text, "页面不应再显示原始状态 JSON")
        self.assertNotIn('"queue"', page.text)
        res = self.client.post(
            "/setup/explore?token=secret-token",
            data={"url": "https://www.douyin.com/video/1234567890123"},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 303)
        res = self.client.post(
            "/setup/comment?token=secret-token",
            data={"url": "https://www.douyin.com/video/1234567890123", "text": "好看"},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 303)
        res = self.client.post(
            "/setup/reply?token=secret-token",
            data={"url": "https://www.douyin.com/video/1234567890123", "target": "原评论", "text": "回复"},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 303)
        res = self.client.post(
            "/setup/ai?token=secret-token",
            data={"autonomy_enabled": "1", "persona": "测试人格", "script": "测试剧本", "autonomy_interval_minutes": "30"},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 303)

    def test_setup_activity_saves_and_bind_match(self):
        page = self.client.get("/setup?token=secret-token")
        self.assertIn("/setup/activity", page.text)
        self.assertIn("/setup/bind-match", page.text)
        res = self.client.post(
            "/setup/activity?token=secret-token",
            data={"auto_activity_enabled": "1", "read_shared_video": "1",
                  "auto_activity_interval_minutes": "30", "watch_creator_interval_minutes": "20"},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 303)
        self.assertTrue(self.core.config.get("auto_activity_enabled"))
        self.assertTrue(self.core.config.get("read_shared_video"))
        res = self.client.post(
            "/setup/bind-match?token=secret-token", data={"query": "小林"},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 303)
        self.assertEqual(self.core.peer.get("key"), "peer-a")

    def test_setup_browser_saves_lite_options(self):
        page = self.client.get("/setup?token=secret-token")
        self.assertIn("/setup/browser", page.text)
        res = self.client.post(
            "/setup/browser?token=secret-token",
            data={"browser_lite": "1", "browser_window_width": "900",
                  "browser_window_height": "700", "browser_executable": ""},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 303)
        self.assertTrue(self.core.config.get("browser_lite"))
        self.assertEqual(self.core.config.get("browser_window_width"), 900)

    def test_conversations_page_and_unbind(self):
        page = self.client.get("/setup/conversations?token=secret-token")
        self.assertEqual(page.status_code, 200)
        self.assertIn("小林", page.text)
        self.assertIn("绑定这个会话", page.text)
        self.client.post("/setup/bind-match?token=secret-token", data={"query": "小林"}, follow_redirects=False)
        self.assertIn("peer-a", self.core.peers)
        res = self.client.post("/setup/unbind?token=secret-token", data={"peer_key": "peer-a"}, follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(self.core.peers, {})
        self.assertFalse(self.core.listening)

    def test_bad_token_and_group(self):
        self.assertEqual(self.client.get("/v1/status", headers={"authorization": "Bearer x"}).status_code, 401)
        self.service.browser.snapshot = {**self.service.browser.snapshot,
                                          "peer": {**self.service.browser.snapshot["peer"], "conversation_type": "group"}}
        self.client.post("/v1/control", json={"action": "start"}, headers=self.auth)
        res = self.client.post("/v1/send", json={"peerKey": "peer-a", "text": "hi"}, headers=self.auth)
        self.assertEqual(res.status_code, 200)


if __name__ == "__main__":
    unittest.main()
