"""whale_self 的纯函数测试（A-12 补齐：插件单测从 0 起）。

守护的行为：红线过滤、trait 词化、自省窗口解析。
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_self" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    pkg.api = api
    core = types.ModuleType("astrbot.core")
    core.__path__ = []
    core_star = types.ModuleType("astrbot.core.star")
    core_star.__path__ = []
    core_filter = types.ModuleType("astrbot.core.star.filter")
    core_filter.__path__ = []
    command_mod = types.ModuleType("astrbot.core.star.filter.command")
    command_mod.GreedyStr = str
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
        "astrbot.core": core,
        "astrbot.core.star": core_star,
        "astrbot.core.star.filter": core_filter,
        "astrbot.core.star.filter.command": command_mod,
    }.items():
        # 强制覆盖：别的测试可能先塞了 MagicMock 版 filter
        sys.modules[name] = mod


def load_plugin():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_self_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


selfmod = load_plugin()


class RedlineTest(unittest.TestCase):
    def test_redline_words_are_blocked(self):
        for word in ("名字", "身份", "主人", "安全", "边界"):
            self.assertTrue(selfmod._check_redline(f"把我{word}改掉"), word)

    def test_normal_text_passes(self):
        self.assertFalse(selfmod._check_redline("说话别那么冲"))
        self.assertFalse(selfmod._check_redline(""))


class TraitWordTest(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(selfmod._trait_word("可爱", 0.95), "特别可爱")
        self.assertEqual(selfmod._trait_word("可爱", 0.8), "挺可爱")
        self.assertEqual(selfmod._trait_word("可爱", 0.5), "有点可爱")
        self.assertEqual(selfmod._trait_word("可爱", 0.2), "偶尔有点可爱")


class WindowTest(unittest.TestCase):
    def test_parses_valid(self):
        self.assertEqual(selfmod._parse_window("09:00-12:00"), (540, 720))

    def test_rejects_invalid(self):
        self.assertIsNone(selfmod._parse_window("25:00-12:00"))
        self.assertIsNone(selfmod._parse_window("乱写"))

    def test_empty(self):
        self.assertIsNone(selfmod._parse_window(""))


class PatchChannelTest(unittest.TestCase):
    """B1/B2：她提的修改要落 pending，主人 apply 才生效。"""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.p1 = patch.object(selfmod, "PATCH_PENDING", base / "pending")
        self.p2 = patch.object(selfmod, "PATCH_APPLIED", base / "applied")
        self.p1.start()
        self.p2.start()

        class Ev:
            unified_msg_origin = "webchat:FriendMessage:u1"

            def get_sender_id(self):
                return "wxid_c5jpthmgpy6222"

        self.ev = Ev()
        self.main = selfmod.Main.__new__(selfmod.Main)
        self.main.self_data = {"version": 1, "items": [], "traits": {}, "goals": []}

    def tearDown(self):
        self.p1.stop()
        self.p2.stop()
        self.tmp.cleanup()

    def test_propose_lands_in_pending(self):
        out = asyncio_run(
            self.main.propose_patch(self.ev, "说话再软一点", "最近太冲了")
        )
        self.assertIn("待审", out)
        patches = selfmod._list_patches()
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0]["after"], "说话再软一点")
        self.assertEqual(patches[0]["status"], "pending")

    def test_redline_rejected(self):
        out = asyncio_run(
            self.main.propose_patch(self.ev, "把名字改成小蓝鱼", "想换个名字")
        )
        self.assertIn("红线", out)
        self.assertEqual(selfmod._list_patches(), [])

    def test_empty_after_rejected(self):
        out = asyncio_run(self.main.propose_patch(self.ev, "   ", "x"))
        self.assertIn("不能为空", out)
        self.assertEqual(selfmod._list_patches(), [])

    def test_prune_keeps_last_n(self):
        selfmod.PATCH_APPLIED.mkdir(parents=True, exist_ok=True)
        for i in range(35):
            (selfmod.PATCH_APPLIED / f"p_{i:03d}.json").write_text(
                "{}", encoding="utf-8"
            )
        selfmod._prune_applied(keep=30)
        self.assertEqual(len(list(selfmod.PATCH_APPLIED.glob("*.json"))), 30)


class StyleDedupeTest(unittest.TestCase):
    STYLES = [
        "发现帮你分析担心时，可能更像在显得会理。以后先接住情绪，再拆问题，语气收一点，别冲。",
        "说话收着点：先接住情绪，再拆问题；判断别讲太满，给修正留余地。凶不是聪明。",
        "回答前先想三秒；先接住情绪再拆问题，判断别讲满，语气收一点，别冲。",
        "说话前先停一下，让冲到嘴边的话缓一缓；先接住情绪再拆问题，判断别讲满。",
        "主人在喜欢时可以多发表情包",
    ]

    def test_style_dedupe_keeps_latest_and_distinct(self):
        out = selfmod._dedupe_style_texts(self.STYLES)
        self.assertEqual(out, [self.STYLES[3], self.STYLES[4]])

    def test_inject_self_uses_deduped_style(self):
        main = selfmod.Main.__new__(selfmod.Main)
        main.self_data = {
            "traits": {},
            "items": [{"key": "style", "text": t} for t in self.STYLES],
            "goals": [],
            "changes": [],
        }
        req = types.SimpleNamespace(system_prompt="", prompt="")
        asyncio_run(main.inject_self(types.SimpleNamespace(), req))
        self.assertIn("说话前先停一下", req.system_prompt)
        self.assertIn("主人在喜欢时可以多发表情包", req.system_prompt)
        self.assertNotIn("发现帮你分析担心时", req.system_prompt)


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


if __name__ == "__main__":
    unittest.main()
