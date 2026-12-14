"""星汐注入的分段预算测试（任务书 C2）。

守护的行为：
  - 检索命中优先，不会被固定段挤没（「咖啡」这种具体问题必须能捞到旧事）
  - 总长不超预算
  - 两个不同问题注入内容不同（以前 query 不同、注入完全一样）

这些用例读真实档案目录（D:\\DeepSeekHarness\\memory），目录不在就跳过。
"""

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_xingxi" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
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
    spec = importlib.util.spec_from_file_location("xingxi_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


xingxi = load_plugin()


class BudgetConfigTest(unittest.TestCase):
    def test_search_has_reserved_share(self):
        """检索段保底必须够放几条旧事；以前剩 45 字直接整块丢弃。"""
        self.assertGreaterEqual(xingxi.SEARCH_BUDGET, 600)

    def test_self_diary_is_small(self):
        """自写日记不再独占 2 篇 ×500。"""
        self.assertLessEqual(xingxi.SELF_DIARY_BUDGET, 400)

    def test_intro_mentions_experience(self):
        self.assertIn("经历过", xingxi.INTRO)


@unittest.skipUnless(
    (xingxi.ARCHIVE / "微信日记").is_dir(), "档案目录不在，跳过集成用例"
)
class BuildTest(unittest.TestCase):
    def setUp(self):
        inst = xingxi.Main.__new__(xingxi.Main)
        inst.context = None
        inst._cache = {}
        inst._last_hit = 0.0
        inst._task = None
        self.inst = inst

    def _build(self, q: str) -> str:
        return asyncio.run(self.inst.build(q))

    def test_budget_not_exceeded(self):
        text = self._build("我一周喝几次咖啡？")
        self.assertLessEqual(len(text), xingxi.BUDGET + 5, len(text))

    def test_two_queries_differ(self):
        """C2 的核心反例：以前不同问题注入内容一模一样。"""
        a = self._build("我一周喝几次咖啡？")
        b = self._build("测试")
        self.assertNotEqual(a, b)

    def test_coffee_query_hits_two_bottles(self):
        text = self._build("我一周喝几次咖啡？")
        self.assertIn("两瓶", text, f"没捞到「两瓶」：{text[:200]}")

    def test_search_block_present_for_specific_query(self):
        text = self._build("我一周喝几次咖啡？")
        self.assertIn("相关旧事", text)


if __name__ == "__main__":
    unittest.main()
