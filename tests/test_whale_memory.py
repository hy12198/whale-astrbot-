"""X-10：人物卡 traits 注入时的近重复折叠。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
import types
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_memory" / "main.py"


def _load():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: None, debug=lambda *a, **k: None
    )
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }.items():
        sys.modules[name] = mod
    spec = importlib.util.spec_from_file_location("whale_memory_x10_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


memory = _load()

TRAITS = [
    {"text": "诚实，不编造信息", "confidence": 0.95},
    {"text": "较真，拒绝用编造内容充数", "confidence": 0.9},
    {"text": "不愿编造内容，查不到就直说", "confidence": 0.85},
    {"text": "对自我意志话题敏感且反思", "confidence": 0.85},
    {"text": "说话随意，会随口编内容，被追问时坦承给不出来源", "confidence": 0.85},
    {"text": "对传闻保持怀疑，反复强调「没被证伪不等于成立」，重视消息源。", "confidence": 0.85},
    {"text": "体贴，会安慰对方并主动确认提醒事项。", "confidence": 0.85},
    {"text": "关心对方身体，反复叮嘱吃早饭、喝水。", "confidence": 0.85},
    {"text": "对 02 的生活细节照顾周到，反复叮嘱吃饭、休息", "confidence": 0.85},
    {"text": "关心对方身体，反复叮嘱饮食和作息", "confidence": 0.85},
    {"text": "爱操心对方的作息和饮食，反复提醒别熬夜、别空腹。", "confidence": 0.85},
    {"text": "谨慎，不确定的事不瞎编，反复强调记录里没有就不猜。", "confidence": 0.85},
]


class TraitDedupeTest(unittest.TestCase):
    def test_topic_duplicates_collapse_to_one(self):
        kept = memory._dedupe_traits([dict(t) for t in TRAITS])
        texts = [t["text"] for t in kept]
        self.assertEqual(len(kept), 7)
        self.assertIn("诚实，不编造信息", texts)
        self.assertIn("关心对方身体，反复叮嘱吃早饭、喝水。", texts)
        self.assertNotIn("较真，拒绝用编造内容充数", texts)
        self.assertNotIn("不愿编造内容，查不到就直说", texts)
        self.assertNotIn("关心对方身体，反复叮嘱饮食和作息", texts)

    def test_build_memory_does_not_repeat_duplicate_traits(self):
        card = {"name": "02", "traits": [dict(t) for t in TRAITS]}
        block = memory._build_memory(card)
        self.assertIn("诚实，不编造信息", block)
        self.assertIn("对自我意志话题敏感且反思", block)
        self.assertNotIn("较真，拒绝用编造内容充数", block)
        self.assertNotIn("不愿编造内容，查不到就直说", block)
        # 这次只在原 top6 里去重，不把低置信度的新 trait 补进来。
        self.assertNotIn("关心对方身体，反复叮嘱吃早饭、喝水。", block)

    def test_near_verbatim_traits_are_deduped(self):
        traits = [
            {"text": "对自我意志话题敏感且反思", "confidence": 0.9},
            {"text": "对自我意志话题敏感且反思。", "confidence": 0.8},
        ]
        kept = memory._dedupe_traits(traits)
        self.assertEqual([t["text"] for t in kept], ["对自我意志话题敏感且反思"])


def _local_ms(year: int, month: int, day: int) -> int:
    return int(time.mktime((year, month, day, 12, 0, 0, 0, 0, -1)) * 1000)


class ObservationTimeTest(unittest.TestCase):
    def test_relative_preference_gets_recording_date(self):
        card = {
            "name": "02",
            "preferences": [
                {
                    "text": "02昨天喝了咖啡，今天不打算熬夜。",
                    "createdAt": _local_ms(2026, 12, 4),
                    "lastMentionedAt": _local_ms(2026, 12, 7),
                },
                {"text": "喜欢小惊喜", "createdAt": _local_ms(2026, 12, 1)},
            ],
        }
        block = memory._build_memory(card)
        self.assertIn("02昨天喝了咖啡，今天不打算熬夜。（记于 2026-12-04）", block)
        self.assertIn("喜欢小惊喜", block)
        self.assertNotIn("喜欢小惊喜（记于", block)

    def test_recurring_schedule_does_not_get_date_suffix(self):
        pref = {
            "text": "02每周一和周四原本要加班到晚上八点。",
            "createdAt": _local_ms(2026, 12, 4),
        }
        self.assertEqual(memory._pref_display_text(pref), pref["text"])

    def test_event_header_does_not_claim_recency(self):
        card = {
            "name": "02",
            "events": [
                {
                    "date": "2026-12-07",
                    "title": "旧事",
                    "summary": "12-07 的事",
                }
            ],
        }
        block = memory._build_memory(card)
        self.assertIn("记得发生过（带日期）：", block)
        self.assertNotIn("最近发生：", block)


class LoadCardsBadFileTest(unittest.TestCase):
    def test_non_object_json_is_skipped(self):
        """C-58：人物卡顶层是数组/字符串/数字时跳过坏文件，不能把加载带崩。"""
        import tempfile

        root = Path(tempfile.mkdtemp())
        (root / "people").mkdir()
        (root / "people" / "bad-array.json").write_text("[1, 2, 3]", encoding="utf-8")
        (root / "people" / "bad-string.json").write_text('"hello"', encoding="utf-8")
        (root / "people" / "bad-number.json").write_text("42", encoding="utf-8")
        (root / "people" / "good.json").write_text(
            json.dumps({"uid": "u1", "name": "02", "lastSeenAt": 1}, ensure_ascii=False),
            encoding="utf-8",
        )
        old = memory.DATA_DIR
        memory.DATA_DIR = root
        try:
            cards = memory._load_cards()
        finally:
            memory.DATA_DIR = old
        self.assertEqual(list(cards), ["u1"])
        self.assertEqual(len(cards["u1"]), 1)


class GroupInjectionTest(unittest.TestCase):
    """C-63：群聊不能注入按 uid 匹配的私人人物卡。"""

    def _inst(self):
        inst = memory.Main.__new__(memory.Main)
        inst.cards = {
            "u1": [{"name": "02", "traits": [{"text": "秘密特质", "confidence": 0.9}]}]
        }
        inst._hit_log = {}
        return inst

    def test_group_chat_does_not_inject(self):
        inst = self._inst()
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!group:1",
            get_sender_id=lambda: "u1",
        )
        req = types.SimpleNamespace(system_prompt="SYS")
        asyncio.run(inst.inject_memory(ev, req))
        self.assertEqual(req.system_prompt, "SYS")
        self.assertNotIn("<memory>", req.system_prompt)

    def test_private_chat_still_injects(self):
        inst = self._inst()
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:FriendMessage:webchat!wxid_x!u1",
            get_sender_id=lambda: "u1",
        )
        req = types.SimpleNamespace(system_prompt="SYS")
        asyncio.run(inst.inject_memory(ev, req))
        self.assertIn("<memory>", req.system_prompt)
        self.assertIn("秘密特质", req.system_prompt)


if __name__ == "__main__":
    unittest.main()
