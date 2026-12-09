"""核心纯函数测试（不依赖 AstrBot 运行时，用 mock 顶掉 astrbot 包）。

覆盖：
  - xingxi 的 importance / recency / grams（三要素打分）
  - relay 的 care 窗口

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_pure -v
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(r"D:\whale-astrbot")


def _install_astrbot_mock() -> None:
    """把 astrbot 相关模块替换成 MagicMock，让插件模块能 import。"""
    if "astrbot" in sys.modules:
        return
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = MagicMock()
    api.star = MagicMock()
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = MagicMock()
    event.filter = MagicMock()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = MagicMock()
    core = types.ModuleType("astrbot.core")
    star_filter = types.ModuleType("astrbot.core.star.filter")
    command = types.ModuleType("astrbot.core.star.filter.command")
    command.GreedyStr = str
    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.event": event,
            "astrbot.api.provider": provider,
            "astrbot.core": core,
            "astrbot.core.star": types.ModuleType("astrbot.core.star"),
            "astrbot.core.star.filter": star_filter,
            "astrbot.core.star.filter.command": command,
        }
    )


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_install_astrbot_mock()
xingxi = load(
    ROOT / "AstrBot/data/plugins/astrbot_plugin_xingxi/main.py", "xingxi_pure"
)


class TestImportance(unittest.TestCase):
    def test_low_for_plain(self):
        self.assertLess(xingxi.importance("今天吃了饭"), 5)

    def test_higher_with_emotion(self):
        plain = xingxi.importance("今天开会")
        emo = xingxi.importance("今天开会开得我特别烦，气死了")
        self.assertGreater(emo, plain)

    def test_capped_at_10(self):
        text = "开心 难过 烦 气 委屈 慌 怕 累 喜欢 讨厌 破防 无语 笑死 哭 心动 炸毛 心疼 感动 失落 焦虑"
        self.assertLessEqual(xingxi.importance(text), 10.0)

    def test_min_one(self):
        self.assertGreaterEqual(xingxi.importance(""), 1.0)


class TestRecency(unittest.TestCase):
    def test_decays_with_time(self):
        fresh = xingxi.recency(0, 5.0)
        old = xingxi.recency(30, 5.0)
        self.assertGreater(fresh, old)

    def test_important_decays_slower(self):
        low = xingxi.recency(30, 1.0)
        high = xingxi.recency(30, 10.0)
        self.assertGreater(high, low)

    def test_in_range(self):
        for days in (0, 1, 7, 30, 90):
            v = xingxi.recency(days, 5.0)
            self.assertGreaterEqual(v, 0.0)
            self.assertLessEqual(v, 1.0)

    def test_fresh_is_one(self):
        self.assertAlmostEqual(xingxi.recency(0, 5.0), 1.0, places=6)


class TestGrams(unittest.TestCase):
    def test_basic(self):
        g = xingxi.grams("今天下雨")
        self.assertIn("今天", g)
        self.assertIn("天下", g)

    def test_empty(self):
        self.assertEqual(xingxi.grams(""), set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
