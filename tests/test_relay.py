"""relay 核心逻辑测试（不依赖 AstrBot，不需要网络）。

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_relay -v
"""

import importlib.util
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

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

    def test_match_exact_target(self):
        m = relay.STICKER_MARK.search("[[sticker:开心/开心_绿领巾海豹坐滑板大笑.jpg]]")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "开心/开心_绿领巾海豹坐滑板大笑.jpg")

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

    def test_blocked_after_fabrication_stops_retry_loop(self):
        saved = dict(relay.CARE_STATE)
        try:
            relay.CARE_STATE["blockedUntil"] = relay.time.time() + 60
            due = relay._care_due(0, 0)
            self.assertFalse(due["due"])
            self.assertEqual(due["reason"], "blocked_after_fabrication")
            relay.CARE_STATE["blockedUntil"] = 0
            self.assertIn("due", relay._care_due(0, 0))
        finally:
            relay.CARE_STATE.clear()
            relay.CARE_STATE.update(saved)

    def test_rest_silences_care(self):
        """C-56：主人说「不想醒」后，主动搭话（care）也要静默。"""
        with tempfile.TemporaryDirectory() as td, mock.patch.object(
            relay, "WAKE_FILE", Path(td) / "wake.json"
        ), mock.patch.object(
            relay,
            "_care_cfg",
            return_value={
                "enabled": True,
                "windows": ["00:00-23:59"],
                "everyMinutes": 1,
                "maxPerDay": 1,
                "onlyMaster": True,
            },
        ):
            saved = dict(relay.CARE_STATE)
            try:
                relay.CARE_STATE["blockedUntil"] = 0
                self.assertTrue(relay._care_due(0, 0).get("due"))
                relay.WAKE_FILE.write_text('{"rest": true}', encoding="utf-8")
                due = relay._care_due(0, 0)
                self.assertFalse(due["due"])
                self.assertEqual(due["reason"], "rest")
            finally:
                relay.CARE_STATE.clear()
                relay.CARE_STATE.update(saved)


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


class TestCarePromptAndGuard(unittest.TestCase):
    """C-25：主动搭话只有首页标题，不能编「点进去看完」。"""

    def test_share_prompt_says_titles_only_and_forbids_watching_claims(self):
        prompt = relay._care_prompt(["恭喜 OpenAI，重回陆地神仙境！", "第二个标题"])
        self.assertIn("恭喜 OpenAI", prompt)
        self.assertIn("只是首页标题", prompt)
        self.assertIn("没点进去", prompt)
        self.assertIn("不许说", prompt)
        self.assertIn("别像报菜名", prompt)

    def test_plain_prompt_allows_only_actions_really_done(self):
        prompt = relay._care_prompt([])
        self.assertIn("只准说你这轮真做过的事", prompt)
        self.assertIn("没点进去就不能说", prompt)
        self.assertIn("只能聊标题本身", prompt)

    def test_incident_sentence_is_flagged(self):
        # 12-21 20:00 原话
        self.assertTrue(relay._care_claims_watched("笑死，点进去又没耐心看完了"))
        self.assertTrue(relay._care_claims_watched("我看了那个视频，讲的挺有意思"))
        self.assertTrue(relay._care_claims_watched("那条视频我看过了"))

    def test_honest_title_only_lines_are_not_flagged(self):
        for line in (
            "这个标题笑死，我没点进去，一条都没看",
            "只看到标题，没看完",
            "首页一条都没点，只看了标题",
            "只把标题看完了，还没点进去",
            "我看了首页标题，觉得挺有意思",
            "B站我都没打开，更别说点进去了",
            "标题看过了，还没点进去",
        ):
            self.assertFalse(relay._care_claims_watched(line), line)

    def test_generate_care_rewrites_watch_claim_once(self):
        prompts = []

        def ask(prompt, session_id):
            prompts.append(prompt)
            if len(prompts) == 1:
                return "笑死，点进去又没耐心看完了"
            return "这标题挺好笑，我没点进去"

        with mock.patch.object(relay, "log", lambda *_a, **_k: None):
            text, error = relay._generate_care(ask, ["恭喜 OpenAI"], now=1)
        self.assertEqual(error, "")
        self.assertIn("没点进去", text)
        self.assertEqual(len(prompts), 2)
        self.assertIn("重写", prompts[1])

    def test_generate_care_drops_when_still_claiming_watch(self):
        prompts = []

        def ask(prompt, session_id):
            prompts.append(prompt)
            return "我点进去看完这条视频了"

        with mock.patch.object(relay, "log", lambda *_a, **_k: None):
            text, error = relay._generate_care(ask, ["恭喜 OpenAI"], now=1)
        self.assertEqual(text, "")
        self.assertEqual(error, "fabricated_action")
        self.assertEqual(len(prompts), 2)

    def test_generate_care_keeps_honest_reply_without_retry(self):
        prompts = []

        def ask(prompt, session_id):
            prompts.append(prompt)
            return "这标题笑死，我没点进去"

        with mock.patch.object(relay, "log", lambda *_a, **_k: None):
            text, error = relay._generate_care(ask, ["恭喜 OpenAI"], now=1)
        self.assertEqual(error, "")
        self.assertIn("没点进去", text)
        self.assertEqual(len(prompts), 1)


class TestProactiveStyleGate(unittest.TestCase):
    """C-73 follow-up: proactive care/share text goes through the voice gate."""

    def test_care_and_share_modules_are_selected(self):
        class Fake:
            def __init__(self, out):
                self.out = out
                self.calls = []

            async def gate_or_rewrite(self, text):
                self.calls.append(text)
                return {"ok": True, "text": self.out}

        care = Fake("改过的搭话")
        share = Fake("改过的分享")
        with (
            mock.patch.object(relay, "_voice_care", care),
            mock.patch.object(relay, "_voice_share", share),
            mock.patch.object(relay, "log", lambda *_a, **_k: None),
        ):
            self.assertEqual(
                relay._style_gate_proactive("原搭话", share=False), ("改过的搭话", "")
            )
            self.assertEqual(
                relay._style_gate_proactive("原分享", share=True), ("改过的分享", "")
            )
        self.assertEqual(care.calls, ["原搭话"])
        self.assertEqual(share.calls, ["原分享"])

    def test_style_gate_rejects_without_text(self):
        class Fake:
            async def gate_or_rewrite(self, text):
                return {"ok": False, "text": "", "reasons": ["care_fish:在吗"]}

        with (
            mock.patch.object(relay, "_voice_care", Fake()),
            mock.patch.object(relay, "log", lambda *_a, **_k: None),
        ):
            self.assertEqual(
                relay._style_gate_proactive("原", share=False),
                ("", "style_gate_rejected"),
            )

    def test_style_gate_passthrough_when_module_missing(self):
        with mock.patch.object(relay, "_voice_care", None):
            self.assertEqual(relay._style_gate_proactive("原", share=False), ("原", ""))


class TestIdempotentReplies(unittest.TestCase):
    """C-26：bridge→relay 超时重投，同一 message_id 只跑一轮、复用首答。"""

    def setUp(self):
        self._saved = (
            relay.IDEM_FILE,
            dict(relay._IDEM_DONE),
            dict(relay._IDEM_INFLIGHT),
            relay._IDEM_LOADED,
            relay.log,
            relay.ask_astrobot,
            dict(relay._INBOUND_SEEN),
        )
        self._tmp = tempfile.TemporaryDirectory()
        relay.IDEM_FILE = Path(self._tmp.name) / "replies.json"
        relay._IDEM_DONE.clear()
        relay._IDEM_INFLIGHT.clear()
        relay._IDEM_LOADED = False
        relay.log = lambda *_a, **_k: None
        relay._INBOUND_SEEN.clear()

    def tearDown(self):
        (IDEM_FILE, done, inflight, loaded, log_fn, ask, seen) = self._saved
        relay._IDEM_DONE.clear()
        relay._IDEM_DONE.update(done)
        relay._IDEM_INFLIGHT.clear()
        relay._IDEM_INFLIGHT.update(inflight)
        relay._IDEM_LOADED = loaded
        relay.IDEM_FILE = IDEM_FILE
        relay.log = log_fn
        relay.ask_astrobot = ask
        relay._INBOUND_SEEN.clear()
        relay._INBOUND_SEEN.update(seen)
        self._tmp.cleanup()

    def test_same_key_runs_compute_once(self):
        calls = []

        def compute():
            calls.append(1)
            return {"ok": True, "action": "reply", "bubbles": ["first"]}

        first = relay._idempotent_call("chat|m1", compute)
        second = relay._idempotent_call("chat|m1", compute)
        self.assertEqual(first, second)
        self.assertEqual(calls, [1])

    def test_concurrent_retry_waits_for_first_without_second_compute(self):
        started = threading.Event()
        release = threading.Event()
        calls = []
        results = []

        def compute():
            calls.append(1)
            started.set()
            release.wait(timeout=5)
            return {"ok": True, "action": "reply", "bubbles": ["first"]}

        t1 = threading.Thread(
            target=lambda: results.append(relay._idempotent_call("chat|m2", compute))
        )
        t1.start()
        self.assertTrue(started.wait(timeout=2))
        t2 = threading.Thread(
            target=lambda: results.append(relay._idempotent_call("chat|m2", compute))
        )
        t2.start()
        deadline = time.time() + 2
        while len(relay._IDEM_INFLIGHT) < 1 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(calls, [1])
        release.set()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.assertEqual(calls, [1])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])

    def test_text_reply_survives_restart_via_disk(self):
        relay._idempotent_call(
            "chat|m3", lambda: {"ok": True, "action": "reply", "bubbles": ["first"]}
        )
        # 模拟 relay 重启：内存清空，重新从 IDEM_FILE 读
        relay._IDEM_DONE.clear()
        relay._IDEM_LOADED = False
        calls = []

        def compute():
            calls.append(1)
            return {"ok": True, "action": "reply", "bubbles": ["second"]}

        out = relay._idempotent_call("chat|m3", compute)
        self.assertEqual(out["bubbles"], ["first"])
        self.assertEqual(calls, [])

    def test_real_http_timeout_retry_gets_first_answer(self):
        """模拟 23:18 事故：客户端读超时后重投，第二次拿到第一轮回答，模型只跑一次。"""
        started = threading.Event()
        release = threading.Event()
        calls = []

        def fake_ask(text, username, session_id):
            calls.append(text)
            started.set()
            release.wait(timeout=5)
            return "第一份回答，内容比较长"

        relay.ask_astrobot = fake_ask
        body = {
            "text": "同一句话",
            "chat_id": "c1",
            "user_id": "u1",
            "message_id": "m1",
            "chat_type": "private",
        }
        server = relay.ThreadingHTTPServer(("127.0.0.1", 0), relay.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{port}/webhook/wechat"
        first_errors = []
        try:
            with mock.patch.object(relay, "_inbound_is_duplicate", lambda *_a, **_k: False):
                def first_call():
                    try:
                        requests.post(url, json=body, timeout=(2, 0.2))
                    except Exception as exc:  # 读超时正是事故的触发条件
                        first_errors.append(exc)

                t1 = threading.Thread(target=first_call)
                t1.start()
                self.assertTrue(started.wait(timeout=3))
                second = []

                def second_call():
                    second.append(requests.post(url, json=dict(body), timeout=5).json())

                t2 = threading.Thread(target=second_call)
                t2.start()
                time.sleep(0.4)
                release.set()
                t1.join(timeout=5)
                t2.join(timeout=5)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(len(first_errors), 1)
        self.assertEqual(calls, ["同一句话"])
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0]["bubbles"], ["第一份回答，内容比较长"])

    def test_sticker_reply_not_written_to_disk(self):
        relay._idempotent_call(
            "chat|m4",
            lambda: {
                "ok": True,
                "action": "reply",
                "bubbles": ["hi"],
                "sticker": {"id": "s1"},
            },
        )
        self.assertNotIn("sticker", relay.IDEM_FILE.read_text(encoding="utf-8"))


class _FakeWebhookHandler(relay.Handler):
    def __init__(self, body):
        self._test_body = body
        self.sent = []

    def _body(self):
        return self._test_body

    def _json(self, obj, status=200):
        self.sent.append((status, obj))


class TestWebhookIdempotency(unittest.TestCase):
    def setUp(self):
        self._saved = (
            relay.IDEM_FILE,
            dict(relay._IDEM_DONE),
            dict(relay._IDEM_INFLIGHT),
            relay._IDEM_LOADED,
            relay.log,
            relay.ask_astrobot,
            dict(relay._INBOUND_SEEN),
        )
        self._tmp = tempfile.TemporaryDirectory()
        relay.IDEM_FILE = Path(self._tmp.name) / "replies.json"
        relay._IDEM_DONE.clear()
        relay._IDEM_INFLIGHT.clear()
        relay._IDEM_LOADED = False
        relay.log = lambda *_a, **_k: None
        relay._INBOUND_SEEN.clear()

    def tearDown(self):
        (IDEM_FILE, done, inflight, loaded, log_fn, ask, seen) = self._saved
        relay._IDEM_DONE.clear()
        relay._IDEM_DONE.update(done)
        relay._IDEM_INFLIGHT.clear()
        relay._IDEM_INFLIGHT.update(inflight)
        relay._IDEM_LOADED = loaded
        relay.IDEM_FILE = IDEM_FILE
        relay.log = log_fn
        relay.ask_astrobot = ask
        relay._INBOUND_SEEN.clear()
        relay._INBOUND_SEEN.update(seen)
        self._tmp.cleanup()

    def test_two_webhooks_with_same_message_id_call_model_once(self):
        calls = []

        def fake_ask(text, username, session_id):
            calls.append(text)
            return "第一份回答"

        relay.ask_astrobot = fake_ask
        body = {
            "text": "同一句话",
            "chat_id": "c1",
            "user_id": "u1",
            "message_id": "m1",
            "chat_type": "private",
        }
        with mock.patch.object(relay, "_inbound_is_duplicate", lambda *_a, **_k: False):
            h1 = _FakeWebhookHandler(body)
            h1.webhook_wechat()
            h2 = _FakeWebhookHandler(dict(body))
            h2.webhook_wechat()
        self.assertEqual(calls, ["同一句话"])
        self.assertEqual(h1.sent[0][1], h2.sent[0][1])
        self.assertEqual(h1.sent[0][1]["bubbles"], ["第一份回答"])


class TestCareTimeline(unittest.TestCase):
    """C-29：主动搭话发出后要写进「她的一天」时间线。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = (relay.TIMELINE_DIR, dict(relay.CARE_STATE), relay.log)
        relay.TIMELINE_DIR = Path(self._tmp.name) / "timeline"
        relay.CARE_STATE.clear()
        relay.CARE_STATE.update({"lastTs": 0, "day": "", "count": 0, "blockedUntil": 0.0})
        relay.log = lambda *_a, **_k: None

    def tearDown(self):
        relay.TIMELINE_DIR, state, log_fn = self._old
        relay.CARE_STATE.clear()
        relay.CARE_STATE.update(state)
        relay.log = log_fn
        self._tmp.cleanup()

    def test_care_sent_appends_timeline_line(self):
        h = _FakeWebhookHandler({"chatId": "c", "name": "主人", "text": "hi"})
        h.path = "/api/care/sent"
        h.do_POST()
        day = time.strftime("%Y-%m-%d")
        path = relay.TIMELINE_DIR / f"{day}.md"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(h.sent[0][0], 200)
        self.assertTrue(text.startswith(f"# {day} 时间线"))
        self.assertIn("搭话｜主动发了一条消息", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
