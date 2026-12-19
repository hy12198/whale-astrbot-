"""whale_diary 的显著性打分测试（2026-12-13 审计 P1-3：插件零单测）。

salience = 0.40*情感强度 + 0.35*自我相关 + 0.25*叙事连接
这三条轴决定「哪一轮值得记进日记」，打偏了日记就会记流水账。
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_diary" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None)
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
    spec = importlib.util.spec_from_file_location("whale_diary_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


diary = load_plugin()


class ScoreTest(unittest.TestCase):
    def test_plain_exchange_scores_low(self):
        got = diary._score("嗯", "好", 0.0, set())
        self.assertLess(got["total"], 4.0)
        self.assertEqual(got["emotional_arousal"], 3.0)
        self.assertEqual(got["self_relevance"], 3.0)
        self.assertEqual(got["narrative_connectivity"], 3.0)

    def test_emotion_words_raise_arousal(self):
        low = diary._score("今天上班", "嗯", 0.0, set())
        high = diary._score("今天特别难过，烦死了，委屈", "我懂", 0.0, set())
        self.assertGreater(high["emotional_arousal"], low["emotional_arousal"])

    def test_emotion_intensity_adds_to_arousal(self):
        calm = diary._score("今天上班", "嗯", 0.0, set())
        intense = diary._score("今天上班", "嗯", 1.0, set())
        self.assertAlmostEqual(
            intense["emotional_arousal"] - calm["emotional_arousal"], 4.0, places=1
        )

    def test_self_words_only_count_user_side(self):
        """自我相关只看主人说了什么；她的回复里全是「我」也不该抬高。"""
        user = diary._score("我觉得我应该决定", "随便", 0.0, set())
        bot = diary._score("今天天气", "我觉得我应该决定", 0.0, set())
        self.assertGreater(user["self_relevance"], bot["self_relevance"])
        self.assertEqual(bot["self_relevance"], 3.0)

    def test_shared_bigrams_raise_connectivity(self):
        text = "咖啡一周两瓶"
        recent = {text[i : i + 2] for i in range(len(text) - 1)}
        linked = diary._score("咖啡一周两瓶", "记得", 0.0, recent)
        fresh = diary._score("别的什么话题", "记得", 0.0, set())
        self.assertGreater(
            linked["narrative_connectivity"], fresh["narrative_connectivity"]
        )

    def test_all_dimensions_capped_at_ten(self):
        text = "".join(diary.EMOTION_WORDS) + "".join(diary.SELF_WORDS)
        bigrams = {text[i : i + 2] for i in range(len(text) - 1)}
        got = diary._score(text, text, 1.0, bigrams)
        for key in ("emotional_arousal", "self_relevance", "narrative_connectivity"):
            self.assertLessEqual(got[key], 10.0, key)

    def test_total_uses_documented_weights(self):
        got = diary._score("难过", "我懂", 0.5, set())
        expect = round(
            0.40 * got["emotional_arousal"]
            + 0.35 * got["self_relevance"]
            + 0.25 * got["narrative_connectivity"],
            2,
        )
        self.assertEqual(got["total"], expect)

    def test_empty_input_is_safe(self):
        got = diary._score("", "", 0.0, set())
        self.assertEqual(got["total"], 3.0)


@unittest.skipUnless(
    (
        ROOT / "AstrBot" / "data" / "plugins" / "astrbot_plugin_whale_diary"
        / "data" / "memory.db"
    ).exists(),
    "记忆库不在，跳过检索用例",
)
class SearchTest(unittest.TestCase):
    """任务书 C3：检索窗口不能只取最新 300 行，且要搜 reply。"""

    def setUp(self):
        import sqlite3

        db = (
            ROOT / "AstrBot" / "data" / "plugins" / "astrbot_plugin_whale_diary"
            / "data" / "memory.db"
        )
        self.con = sqlite3.connect(db)
        inst = diary.Main.__new__(diary.Main)
        inst.con = self.con
        inst._last_hit = 0.0
        self.inst = inst

    def tearDown(self):
        self.con.close()

    def test_hits_reply_column(self):
        """「一周两瓶」是她自己说的，只在 reply 里。"""
        hits = self.inst._search("我一周喝几次咖啡？", limit=8)
        self.assertTrue(
            any("两瓶" in (h[4] or "") for h in hits),
            [h[4][:40] for h in hits],
        )

    def test_old_days_reachable(self):
        """11-18 必须进候选（以前 LIMIT 300 把它挤掉了）。

        2026-12-19 修日期漂移：`_search` 默认 `days=30`，11-18 从 12-19 起就出了
        窗口，用例开始自坏。这里按 11-18 到今天的天数放宽窗口——测的是「旧日期
        仍在候选里、没有被 LIMIT 挤掉」，不是「默认窗口多大」。
        """
        import time

        span_days = int(
            (time.time() - time.mktime(time.strptime("2026-11-18", "%Y-%m-%d")))
            / 86400
        ) + 2
        hits = self.inst._search("我一周喝几次咖啡？", limit=8, days=span_days)
        self.assertIn("2026-11-18", [h[2] for h in hits])

    def test_returns_five_tuple(self):
        for hit in self.inst._search("咖啡", limit=2):
            self.assertEqual(len(hit), 5)


if __name__ == "__main__":
    unittest.main()
