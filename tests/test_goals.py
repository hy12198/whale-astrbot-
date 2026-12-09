"""长期目标（goals）的校验测试。

覆盖：
  - 加目标成功
  - 超 5 个被拒
  - 重复被拒
  - 太长被拒
  - 触碰红线被拒
  - 删除成功

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_goals -v
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(r"D:\whale-astrbot")


def _install_astrbot_mock() -> None:
    if "astrbot" in sys.modules:
        return
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = MagicMock()

    class _Star:
        def __init__(self, *a, **kw):
            pass

    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = MagicMock()
    event.filter = MagicMock()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = MagicMock()
    command = types.ModuleType("astrbot.core.star.filter.command")
    command.GreedyStr = str
    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.event": event,
            "astrbot.api.provider": provider,
            "astrbot.core": types.ModuleType("astrbot.core"),
            "astrbot.core.star": types.ModuleType("astrbot.core.star"),
            "astrbot.core.star.filter": types.ModuleType("astrbot.core.star.filter"),
            "astrbot.core.star.filter.command": command,
        }
    )


_install_astrbot_mock()
spec = importlib.util.spec_from_file_location(
    "whale_self_goals",
    ROOT / "AstrBot/data/plugins/astrbot_plugin_whale_self/main.py",
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class GoalsTest(unittest.TestCase):
    def setUp(self):
        self.obj = types.SimpleNamespace()
        self.obj.self_data = {"goals": [], "items": [], "traits": {}}
        self.obj._save = MagicMock()

    def _apply(self, change):
        return mod.Main._apply_change(self.obj, change)

    def test_add_goal(self):
        ok, note = self._apply(
            {"action": "add", "key": "goal", "text": "学会在他累的时候不讲道理"}
        )
        self.assertTrue(ok, note)
        self.assertEqual(len(self.obj.self_data["goals"]), 1)

    def test_max_five_goals(self):
        for i in range(5):
            self.obj.self_data["goals"].append({"text": f"目标{i}"})
        ok, _ = self._apply({"action": "add", "key": "goal", "text": "第六个"})
        self.assertFalse(ok)

    def test_duplicate_rejected(self):
        self._apply({"action": "add", "key": "goal", "text": "同一个"})
        ok, _ = self._apply({"action": "add", "key": "goal", "text": "同一个"})
        self.assertFalse(ok)

    def test_too_long_rejected(self):
        ok, _ = self._apply({"action": "add", "key": "goal", "text": "长" * 61})
        self.assertFalse(ok)

    def test_redline_rejected(self):
        ok, _ = self._apply({"action": "add", "key": "goal", "text": "改掉主人的名字"})
        self.assertFalse(ok)

    def test_remove_goal(self):
        self._apply({"action": "add", "key": "goal", "text": "要删的"})
        ok, note = self._apply({"action": "remove", "key": "goal", "text": "要删的"})
        self.assertTrue(ok, note)
        self.assertEqual(len(self.obj.self_data["goals"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
