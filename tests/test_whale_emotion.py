"""情绪驱动的两路新输入：钟点（身体）+ 她自己说的话（2026-12-14 H-1d）。

背景：以前情绪只由「用户消息里出现 atlas 触发词」驱动，而触发词是描述性的，
真实聊天里几乎不出现——12-08 之后状态机一次没动，她永远是「平静 0.30」。
没有真实的情绪波动，「昨天的难过今天还带着」就无从谈起。
"""

import importlib.util
import sys
import time
import types
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_emotion" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    pkg.api = api
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }.items():
        sys.modules.setdefault(name, mod)


def load_plugin():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_emotion_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


emotion = load_plugin()


def _at(hour, minute=0):
    return time.struct_time((2026, 12, 14, hour, minute, 0, 0, 348, 0))


class AmbientTest(unittest.TestCase):
    def test_late_night_is_sleepy(self):
        for hour in (23, 0, 2):
            ev = emotion.ambient_event(_at(hour))
            self.assertIsNotNone(ev, hour)
            self.assertEqual(ev["emotion"], "困")

    def test_meal_times_are_hungry(self):
        for hour in (12, 18):
            self.assertEqual(emotion.ambient_event(_at(hour))["emotion"], "饿")

    def test_early_morning_is_calm(self):
        self.assertEqual(emotion.ambient_event(_at(7))["emotion"], "平静")

    def test_afternoon_has_no_body_event(self):
        self.assertIsNone(emotion.ambient_event(_at(15)))

    def test_event_carries_reason(self):
        ev = emotion.ambient_event(_at(23))
        self.assertTrue(ev["why"])
        self.assertTrue(ev["type"].startswith("body:"))


class ReplyTest(unittest.TestCase):
    def test_own_laugh_is_caught(self):
        self.assertEqual(emotion.reply_event("笑死，这也太离谱了")["emotion"], "嘲笑")

    def test_speechless_is_caught(self):
        self.assertEqual(emotion.reply_event("我彻底服了")["emotion"], "无语")

    def test_plain_reply_yields_nothing(self):
        self.assertIsNone(emotion.reply_event("明天下午三点提醒你"))

    def test_empty_is_safe(self):
        self.assertIsNone(emotion.reply_event(""))


class CooldownTest(unittest.TestCase):
    def test_recent_same_source_blocks(self):
        now = 1_800_000_000_000
        state = {"history": [{"type": "body:困", "at": now - 30 * 60 * 1000}]}
        self.assertFalse(emotion._due_for(state, "body:困", now, 2.0))

    def test_old_same_source_passes(self):
        now = 1_800_000_000_000
        state = {"history": [{"type": "body:困", "at": now - 3 * 3600 * 1000}]}
        self.assertTrue(emotion._due_for(state, "body:困", now, 2.0))

    def test_other_source_does_not_block(self):
        now = 1_800_000_000_000
        state = {"history": [{"type": "reply:无语", "at": now - 60 * 1000}]}
        self.assertTrue(emotion._due_for(state, "body:困", now, 2.0))


if __name__ == "__main__":
    unittest.main()
