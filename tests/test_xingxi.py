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

    def test_intro_mentions_experience(self):
        self.assertIn("经历过", xingxi.INTRO)


class InjectionSplitTest(unittest.TestCase):
    """X-2：自写日记/当天微信日记原文/旧 B 站日报都不能再混进 system。"""

    def test_self_diary_and_today_raw_chat_are_not_injected(self):
        import tempfile
        import time
        from unittest.mock import patch

        today = time.strftime("%Y-%m-%d")
        old = time.strftime("%Y-%m-%d", time.localtime(time.time() - 3 * 86400))
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "微信日记").mkdir()
            (root / "日记").mkdir()
            (root / "B站日报").mkdir()
            (root / "微信日记" / f"{today}.md").write_text(
                "- **02**：TODAY_SECRET_MARKER 咖啡两瓶\n", encoding="utf-8"
            )
            (root / "日记" / f"{today}.md").write_text(
                "SELF_DIARY_SECRET_MARKER\n", encoding="utf-8"
            )
            (root / "微信日记" / f"{old}.md").write_text(
                "- **02**：OLD_SECRET_MARKER 咖啡两瓶 "
                + "这是一段足够长的旧事记录，用来让检索段超过八十字的注入门槛。"
                + "\n",
                encoding="utf-8",
            )
            (root / "B站日报" / f"{old}.md").write_text(
                "**标题**：OLD_BILI_MARKER\n", encoding="utf-8"
            )
            inst = xingxi.Main.__new__(xingxi.Main)
            inst._cache = {}
            inst._last_hit = 0.0
            with patch.object(xingxi, "ARCHIVE", root), patch.object(
                xingxi, "ENTITY_DB", root / "no-entity.db"
            ):
                out = asyncio.run(inst.build("咖啡两瓶"))
            self.assertNotIn("TODAY_SECRET_MARKER", out)
            self.assertNotIn("SELF_DIARY_SECRET_MARKER", out)
            self.assertNotIn("OLD_BILI_MARKER", out)
            self.assertNotIn("你自己写的日记", out)
            self.assertNotIn(f"【{today} 日记】", out)
            self.assertIn("OLD_SECRET_MARKER", out)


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
