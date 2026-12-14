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
    spec = importlib.util.spec_from_file_location("context_bus_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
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
        for head in ("【B站值班记忆】", "【自己想做的事】", "【草稿】"):
            self.assertTrue(bus._is_memory(head + "内容"), head)

    def test_old_heads_still_compressible(self):
        for head in ("【相关旧事】", "【日记】", "【长期档案】"):
            self.assertTrue(bus._is_memory(head + "内容"), head)


if __name__ == "__main__":
    unittest.main()
