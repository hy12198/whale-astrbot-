"""草稿回灌 + 命令不重试 的回归测试（2026-12-12 新增）。"""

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

_alive_spec = importlib.util.spec_from_file_location(
    "alive_test", ROOT / "plugins" / "astrbot_plugin_whale_alive" / "main.py"
)
alive = importlib.util.module_from_spec(_alive_spec)
_alive_spec.loader.exec_module(alive)

_relay_spec = importlib.util.spec_from_file_location(
    "relay_cmd_test", ROOT / "whale-relay.py"
)
relay = importlib.util.module_from_spec(_relay_spec)
_relay_spec.loader.exec_module(relay)
relay.log = lambda m: None


class DraftExcerptTest(unittest.TestCase):
    def test_extract_owner_and_last_block(self):
        content = (
            "# 2026-12-12 草稿\n\n## 主人留言\n- 16:56 主人：在干嘛呢\n\n"
            "## 16:45 自由时间\n翻记忆找那个钩子\n\n## 17:30 醒着\n接着把线索记下来\n"
        )
        out = alive._draft_excerpt(content)
        self.assertIn("在干嘛呢", out)
        self.assertIn("接着把线索记下来", out)
        self.assertNotIn("翻记忆找那个钩子", out)  # 只取最后一段醒着

    def test_empty(self):
        self.assertEqual(alive._draft_excerpt(""), "")


class CommandRetryTest(unittest.TestCase):
    def test_command_not_retried(self):
        """命令有副作用（/wants do 会真去做事），失败一次就该停。"""
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise RuntimeError("stream truncated (no complete event)")

        with patch.object(relay, "_ask_once", side_effect=boom), patch.object(
            relay.time, "sleep"
        ):
            with self.assertRaises(RuntimeError):
                relay.ask_astrobot("/wants do", "u", "s")
        self.assertEqual(len(calls), 1)

    def test_normal_message_retries_three(self):
        """普通消息内容类失败 → 重试 3 次（1 次初始 + 2 次重试）。"""
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise RuntimeError("stream truncated (no complete event)")

        with patch.object(relay, "_ask_once", side_effect=boom), patch.object(
            relay.time, "sleep"
        ):
            with self.assertRaises(RuntimeError):
                relay.ask_astrobot("在吗", "u", "s")
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
