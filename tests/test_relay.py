"""relay 核心逻辑测试（不依赖 AstrBot，不需要网络）。

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_relay -v
"""

import importlib.util
import tempfile
import unittest
from pathlib import Path

RELAY = Path(r"D:\whale-astrbot\whale-relay.py")


def load_relay():
    spec = importlib.util.spec_from_file_location("whale_relay", RELAY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # 只执行模块级定义，不会启动服务器
    return mod


relay = load_relay()


class TestWindow(unittest.TestCase):
    def test_parse_window_ok(self):
        self.assertEqual(relay._parse_window("09:00-12:00"), (540, 720))

    def test_parse_window_cross_day(self):
        # 跨天窗口用 start > end 表示（_in_windows 里有专门分支处理）
        start, end = relay._parse_window("22:00-02:00")
        self.assertGreater(start, end)
        self.assertEqual(start, 1320)
        self.assertEqual(end, 120)

    def test_parse_window_bad(self):
        self.assertIsNone(relay._parse_window("abc"))
        self.assertIsNone(relay._parse_window("25:00-26:00"))


class TestInWindows(unittest.TestCase):
    def test_inside(self):
        self.assertTrue(relay._in_windows(600, [(540, 720)]))

    def test_outside(self):
        self.assertFalse(relay._in_windows(800, [(540, 720)]))

    def test_empty(self):
        self.assertFalse(relay._in_windows(600, []))


class TestStickerMark(unittest.TestCase):
    def test_match(self):
        m = relay.STICKER_MARK.search("今天好累 [[sticker:无语]] 真的")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "无语")

    def test_match_with_space(self):
        m = relay.STICKER_MARK.search("[[sticker: 开心 ]]")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "开心")

    def test_no_mark(self):
        self.assertIsNone(relay.STICKER_MARK.search("没有标记"))

    def test_strip(self):
        text = relay.STICKER_STRIP.sub("", "今天好累 [[sticker:无语]] 真的")
        self.assertNotIn("sticker", text)
        self.assertIn("今天好累", text)


class TestCareDue(unittest.TestCase):
    def test_no_due_when_already_sent(self):
        # 今天已经发过（sent_today >= maxPerDay）→ 不该再发
        due = relay._care_due(0, 99)
        self.assertFalse(due.get("due"))

    def test_due_when_never_sent(self):
        due = relay._care_due(0, 0)
        # 是否 due 取决于当前时间窗口，至少结构要对
        self.assertIn("due", due)


class TestStickerJobTTL(unittest.TestCase):
    """C-19：没被领的表情包任务不能一直堆在 gate 里。"""

    def setUp(self):
        self._saved_pending = dict(relay.PENDING)
        self._saved_log = relay.log
        relay.PENDING.clear()
        relay.log = lambda *_a, **_k: None  # 测试别把临时任务写进生产 relay.log

    def tearDown(self):
        relay.PENDING.clear()
        relay.PENDING.update(self._saved_pending)
        relay.log = self._saved_log

    def test_old_job_is_purged(self):
        relay.PENDING["old"] = {"id": "old", "status": "sending", "createdAt": 100.0}
        relay.PENDING["fresh"] = {"id": "fresh", "status": "sending", "createdAt": 905.0}
        self.assertEqual(relay._purge_expired_stickers(now=1000.0), 1)
        self.assertNotIn("old", relay.PENDING)
        self.assertIn("fresh", relay.PENDING)

    def test_legacy_job_without_created_at_is_treated_expired(self):
        relay.PENDING["legacy"] = {"id": "legacy", "status": "sending"}
        self.assertEqual(relay._purge_expired_stickers(now=1000.0), 1)
        self.assertNotIn("legacy", relay.PENDING)

    def test_sticker_jobs_returns_only_fresh_sending(self):
        relay.PENDING["old"] = {"id": "old", "status": "sending", "createdAt": 100.0}
        relay.PENDING["fresh"] = {"id": "fresh", "status": "sending", "createdAt": 905.0}
        relay.PENDING["done"] = {"id": "done", "status": "done", "createdAt": 905.0}
        jobs = relay.sticker_jobs(now=1000.0)
        self.assertEqual([j["id"] for j in jobs], ["fresh"])
        self.assertNotIn("old", relay.PENDING)

    def test_plan_sticker_stamps_created_at(self):
        saved_dir = relay.STICKER_DIR
        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "开心"
            d.mkdir()
            (d / "a.png").write_bytes(b"png")
            relay.STICKER_DIR = Path(td)
            try:
                job = relay.plan_sticker("开心", "chat-1", "wxid-1")
                self.assertIsNotNone(job)
                self.assertIn("createdAt", relay.PENDING[job["id"]])
            finally:
                relay.STICKER_DIR = saved_dir


class TestInboundDedupe(unittest.TestCase):
    def setUp(self):
        relay._INBOUND_SEEN.clear()

    def test_same_chat_and_text_within_window_is_duplicate(self):
        self.assertFalse(relay._inbound_is_duplicate("wxid_a", "你好", 1000.0))
        self.assertTrue(relay._inbound_is_duplicate("wxid_a", "你好", 1000.8))

    def test_different_text_or_chat_is_not_duplicate(self):
        self.assertFalse(relay._inbound_is_duplicate("wxid_a", "你好", 1000.0))
        self.assertFalse(relay._inbound_is_duplicate("wxid_a", "在吗", 1000.2))
        self.assertFalse(relay._inbound_is_duplicate("wxid_b", "你好", 1000.3))

    def test_after_ttl_is_not_duplicate(self):
        self.assertFalse(relay._inbound_is_duplicate("wxid_a", "你好", 1000.0))
        later = 1000.0 + relay.INBOUND_DEDUPE_TTL_S + 0.1
        self.assertFalse(relay._inbound_is_duplicate("wxid_a", "你好", later))


if __name__ == "__main__":
    unittest.main(verbosity=2)
