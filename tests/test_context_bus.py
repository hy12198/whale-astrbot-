"""信息总线（context_bus）的截断逻辑测试。

覆盖 2026-12-13 审计 P1-1：
  - 超预算时不许把记忆切在句子中间
  - 新块（B站值班记忆 / 自己想做的事 / 草稿）也要进「可压缩」名单

插件 import 了 astrbot.*，这里打桩后按文件加载 main.py。
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "z_astrbot_plugin_context_bus" / "main.py"


def _stub_astrbot():
    """AstrBot 没装在测试环境里，喂最小可用的假模块。"""

    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def on_llm_request(self, *_a, **_k):
            return lambda fn: fn

    pkg = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        warning=lambda *a, **k: None,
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
    spec = importlib.util.spec_from_file_location("context_bus_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_plugin_fresh():
    """强制用本文件的桩重新加载，避免别的测试先把 filter 换成 MagicMock。"""
    saved = {
        name: mod for name, mod in list(sys.modules.items())
        if name == "astrbot" or name.startswith("astrbot.")
    }
    for name in list(sys.modules):
        if name == "astrbot" or name.startswith("astrbot."):
            del sys.modules[name]
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("context_bus_fresh_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name in list(sys.modules):
        if name == "astrbot" or name.startswith("astrbot."):
            del sys.modules[name]
    sys.modules.update(saved)
    return mod


bus = load_plugin()


class CutAtBoundaryTest(unittest.TestCase):
    def test_no_cut_when_within_limit(self):
        text = "短句。"
        self.assertEqual(bus._cut_at_boundary(text, 100), text)

    def test_cuts_after_sentence_end(self):
        text = "第一句说完了。第二句也说完。第三句还没说完"
        out = bus._cut_at_boundary(text, len(text) - 3)
        self.assertTrue(out.endswith("。"), out)
        self.assertNotIn("第三句", out)

    def test_never_returns_half_sentence_when_possible(self):
        text = "甲。乙。丙。丁。戊。己。庚。"
        for keep in range(2, len(text)):
            out = bus._cut_at_boundary(text, keep)
            if out:
                self.assertTrue(out.endswith("。"), f"keep={keep} → {out!r}")

    def test_newline_is_acceptable_boundary(self):
        text = "标题行\n- 条目一\n- 条目二很长很长"
        out = bus._cut_at_boundary(text, 10)
        self.assertFalse(out.endswith("长"), out)

    def test_empty_when_keep_zero(self):
        self.assertEqual(bus._cut_at_boundary("随便什么内容", 0), "")


class TrimMemoryTest(unittest.TestCase):
    def test_under_budget_is_noop(self):
        paras = ["【相关旧事】几条。", "人设"]
        self.assertEqual(bus._trim_memory(paras, 1000), paras)

    def test_drops_whole_small_block_first(self):
        paras = ["人设", "【梗百科】" + "词条。" * 30]
        out = bus._trim_memory(paras, len(paras[0]) + 10)
        self.assertEqual(out[0], "人设")
        self.assertEqual(out[1], "")

    def test_big_block_cut_on_sentence_boundary(self):
        big = "【长期档案】" + "这是一句完整的话。" * 400
        paras = ["人设", big]
        out = bus._trim_memory(paras, 1000)
        self.assertLessEqual(sum(len(p) for p in out), 1200)
        self.assertIn("已截断", out[1])
        body = out[1].split("\n…（记忆过长")[0]
        self.assertTrue(body.endswith("。"), body[-20:])

    def test_does_not_touch_non_memory_block(self):
        paras = ["<persona_instructions>" + "人设。" * 500]
        out = bus._trim_memory(paras, 100)
        self.assertEqual(out, paras)

    def test_new_memory_heads_are_compressible(self):
        for head in (
            "【B站值班记忆】",
            "【自己想做的事】",
            "【你自己想做的事】",
            "【草稿】",
            # X-5：T-2/T-3 之后的真实块头
            "【今天 2026-12-16 的完整时间线（程序记的事实，空白就是没记录）】",
            "【你刚不在的 2 小时 10 分】",
            "【你昨天的日记（你的主观叙事，不是时间表）】",
            "【你今天写的日记（你的感受和意义，不是时间表）】",
            "【你翻到的旧事】",
            "【你心里记着的事】",
            "【你心里有数的几件事】",
            "【你确定记着的事】",
            "【你答应/跟主人约好的事】",
            "【你最近放掉的】",
            "【你最近做过的取舍】",
            "【你的周记（最近一周）】",
            "【你的月记（这个月）】",
            "【今天有人来过】",
            "【你评论过的东西有回音】",
            "【最近想问没问出口的】",
        ):
            self.assertTrue(bus._is_memory(head + "内容"), head)

    def test_old_heads_still_compressible(self):
        for head in ("【相关旧事】", "【日记】", "【长期档案】"):
            self.assertTrue(bus._is_memory(head + "内容"), head)

    def test_date_prefixed_memory_pattern(self):
        for head in ("【2026-12-07 刷到的】", "【2026-12-15 你自己写的日记】"):
            self.assertTrue(bus._is_memory(head + "内容"), head)

    def test_keep_heads_are_never_trimmed(self):
        persona = "<persona_instructions>" + "人设。" * 100
        emotion = "【当前情绪：委屈】" + "情绪。" * 100
        anchor = "【时间锚点】现在。" * 20
        memory = "【你昨天的日记（你的主观叙事，不是时间表）】" + "日记。" * 100
        out = bus._trim_memory([persona, emotion, anchor, memory], 100)
        self.assertEqual(out[0], persona)
        self.assertEqual(out[1], emotion)
        self.assertEqual(out[2], anchor)
        self.assertNotEqual(out[3], memory)


class DedupeTest(unittest.TestCase):
    def test_same_text_removed(self):
        p = "【长期档案】" + "同一段记忆。" * 20
        out, removed = bus._dedupe([p, p])
        self.assertEqual(out, [p])
        self.assertEqual(removed, 1)

    def test_same_prefix_but_different_tail_is_not_removed(self):
        prefix = "这是一段开头特别像的回忆。" * 8
        a = prefix + "尾巴甲"
        b = prefix + "尾巴乙"
        out, removed = bus._dedupe([a, b])
        self.assertEqual(len(out), 2)
        self.assertEqual(removed, 0)

    def test_same_body_different_diary_headers_is_removed(self):
        body = "今天写了同样一段日记。" * 8
        a = "【你昨天的日记（你的主观叙事，不是时间表）】\n" + body
        b = "【2026-12-15 你自己写的日记】\n" + body
        out, removed = bus._dedupe([a, b])
        self.assertEqual(out, [a])
        self.assertEqual(removed, 1)

    def test_header_with_inline_value_is_not_collapsed(self):
        body = "两段正文完全一样。" * 8
        a = "【当前情绪：开心】\n" + body
        b = "【当前情绪：难过】\n" + body
        out, removed = bus._dedupe([a, b])
        self.assertEqual(len(out), 2)
        self.assertEqual(removed, 0)

    def test_short_body_is_not_merged_across_headers(self):
        a = "【甲】\n短"
        b = "【乙】\n短"
        out, removed = bus._dedupe([a, b])
        self.assertEqual(len(out), 2)
        self.assertEqual(removed, 0)


class UniqueHeadTest(unittest.TestCase):
    def test_every_registered_head_collapses_duplicates(self):
        for head in bus.UNIQUE_HEADS:
            first = f"{head}\n第一份正文。"
            second = f"{head}\n第二份正文。"
            out, removed = bus._dedupe_unique_heads([first, second])
            self.assertEqual(len(out), 1, head)
            self.assertEqual(removed, 1, head)

    def test_date_timeline_pattern_collapses(self):
        first = "【今天 2026-12-16 的完整时间线（程序记的事实，空白就是没记录）】\n甲"
        second = "【今天 2026-12-16 的完整时间线（程序记的事实，空白就是没记录）】\n乙"
        out, removed = bus._dedupe_unique_heads([first, second])
        self.assertEqual(len(out), 1)
        self.assertEqual(removed, 1)

    def test_unregistered_head_is_not_collapsed(self):
        first = "【临时提示】\n甲"
        second = "【临时提示】\n乙"
        out, removed = bus._dedupe_unique_heads([first, second])
        self.assertEqual(len(out), 2)
        self.assertEqual(removed, 0)

    def test_arbitrate_collapses_unique_head_and_logs_budget(self):
        import asyncio
        import types
        from unittest.mock import patch

        plugin = load_plugin_fresh()
        prompt = "【时间锚点】\n甲\n\n【时间锚点】\n乙"
        req = types.SimpleNamespace(system_prompt=prompt)
        inst = plugin.Main(None)
        inst._last_log = 0.0
        calls = []
        with patch.object(
            plugin.logger,
            "info",
            side_effect=lambda *a, **k: calls.append(a[0] if a else ""),
        ):
            asyncio.run(inst.arbitrate(types.SimpleNamespace(), req))
        self.assertEqual(req.system_prompt.count("【时间锚点】"), 1)
        self.assertTrue(
            any(
                "同块头去重 1 段" in call and "预算 14000" in call and "预算内" in call
                for call in calls
            )
        )


class ArbitrateTest(unittest.TestCase):
    def setUp(self):
        self.plugin = load_plugin_fresh()

    def test_arbitrate_dedupes_system_prompt_by_body(self):
        import asyncio
        import types

        body = "今天写了同样一段日记。" * 8
        prompt = (
            "【你昨天的日记（你的主观叙事，不是时间表）】\n" + body
            + "\n\n【2026-12-15 你自己写的日记】\n" + body
        )
        req = types.SimpleNamespace(system_prompt=prompt)
        inst = self.plugin.Main(None)
        asyncio.run(inst.arbitrate(types.SimpleNamespace(), req))
        self.assertEqual(req.system_prompt.count(body), 1)

    def test_over_budget_trims_new_memory_block_but_keeps_keep_heads(self):
        import asyncio
        import types
        from unittest.mock import patch

        persona = "<persona_instructions>" + "人设。" * 80
        timeline = (
            "【今天 2026-12-16 的完整时间线（程序记的事实，空白就是没记录）】\n"
            + "这是当天的一条时间线记录。" * 50
        )
        req = types.SimpleNamespace(system_prompt=persona + "\n\n" + timeline)
        inst = self.plugin.Main(None)
        with patch.object(self.plugin, "MAX_CHARS", 300):
            asyncio.run(inst.arbitrate(types.SimpleNamespace(), req))
        self.assertIn(persona, req.system_prompt)
        self.assertTrue(
            "已截断" in req.system_prompt or "【今天 2026-12-16" not in req.system_prompt
        )
        self.assertLess(len(req.system_prompt), len(persona) + len(timeline))


if __name__ == "__main__":
    unittest.main()
