"""whale_alive 的「主人留言去重」测试（任务书 A6）。

背景：草稿里的「## 主人留言」是在 `on_llm_request` 里追加的，
一次消息触发多轮请求就记多遍——12-13 09:44 那句记了 8 遍。
"""

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_alive" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: lambda fn: fn

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: None
    )
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    pkg.api = api
    # astrbot.core.star.filter.command.GreedyStr —— 插件用它声明命令参数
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
        sys.modules.setdefault(name, mod)


def load_plugin():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("alive_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


alive = load_plugin()


class PersonaSystemTest(unittest.TestCase):
    """任务书 A1：自主路径必须带人格，不能再是裸模型写作文。"""

    @unittest.skipUnless(alive.SELF_FILE.exists(), "self.json 不在，跳过")
    def test_persona_has_identity(self):
        text = alive._persona_system()
        self.assertIn("小鲸鱼（Whaley）", text)

    @unittest.skipUnless(alive.SELF_FILE.exists(), "self.json 不在，跳过")
    def test_persona_includes_goals(self):
        text = alive._persona_system()
        self.assertIn("你想成为的样子", text)

    @unittest.skipUnless(alive.SELF_FILE.exists(), "self.json 不在，跳过")
    def test_persona_includes_traits(self):
        text = alive._persona_system()
        self.assertIn("性格", text)

    def test_persona_has_time_anchor(self):
        text = alive._persona_system()
        self.assertIn("星期", text)
        self.assertIn("现在是", text)

    @unittest.skipUnless(alive.EMOTION_STATE.exists(), "情绪文件不在，跳过")
    def test_persona_includes_emotion(self):
        text = alive._persona_system()
        self.assertIn("当前情绪", text)


class ShareTest(unittest.TestCase):
    """A5：只有「搞成一件事」才值得主动找你，一天最多一次。"""

    def test_worth_sharing_on_result(self):
        self.assertTrue(alive._is_worth_sharing("搞明白大肥鱼这词怎么来的"))
        self.assertTrue(alive._is_worth_sharing("查到无名的技能冷却"))

    def test_not_worth_sharing_on_idle(self):
        self.assertFalse(alive._is_worth_sharing("发呆一会儿"))
        self.assertFalse(alive._is_worth_sharing(""))

    def test_owner_spoke_within_does_not_crash(self):
        self.assertIsInstance(alive._owner_spoke_within(30), bool)


class ShareGateTest(unittest.TestCase):
    """C-73：深醒主动发的那一句也过第二路风格门禁。"""

    def test_gate_uses_rewritten_line(self):
        class Fake:
            async def gate_or_rewrite(self, text):
                return {"ok": True, "text": "改过的近况"}

        with mock.patch.object(alive, "_voice_care", Fake()):
            out, err = asyncio.run(alive._gate_proactive_line("原句"))
        self.assertEqual((out, err), ("改过的近况", ""))

    def test_gate_blocks_rejected_line(self):
        class Fake:
            async def gate_or_rewrite(self, text):
                return {"ok": False, "text": "", "reasons": ["care_fish:在吗"]}

        with mock.patch.object(alive, "_voice_care", Fake()):
            out, err = asyncio.run(alive._gate_proactive_line("原句"))
        self.assertEqual((out, err), ("", "gate_rejected"))

    def test_gate_passthrough_without_module(self):
        with mock.patch.object(alive, "_voice_care", None):
            out, err = asyncio.run(alive._gate_proactive_line("原句"))
        self.assertEqual((out, err), ("原句", ""))


class DriveContextTest(unittest.TestCase):
    """A4：内驱力三源（goals / wants / promises）要进决定 prompt。"""

    def test_includes_goals_with_progress(self):
        text = alive._drive_context()
        self.assertIn("长期目标", text)
        self.assertIn("%", text)  # 带进度

    def test_includes_pending_wants(self):
        text = alive._drive_context()
        self.assertIn("想过但还没做", text)

    def test_includes_open_promises(self):
        text = alive._drive_context()
        self.assertIn("还没兑现", text)

    def test_done_promises_are_excluded(self):
        text = alive._drive_context()
        # 已兑现的那条（后端技术支持）不该再出现
        self.assertNotIn("明天给你后端技术支持", text)


class RepeatTopicTest(unittest.TestCase):
    """A3：连续空转要换题，先得能认出「同一件事」。"""

    def test_same_task_is_repeat(self):
        self.assertTrue(alive._is_repeat("去 B 站看看新番", ["去 B 站看看新番"]))

    def test_same_prefix_is_repeat(self):
        self.assertTrue(
            alive._is_repeat("去B站看看新番有什么", ["去B站看看新番有什么好玩的"])
        )

    def test_keyword_overlap_is_repeat(self):
        self.assertTrue(
            alive._is_repeat("搜索无名的技能冷却", ["查一下无名技能的冷却时间"])
        )

    def test_different_topic_is_not_repeat(self):
        self.assertFalse(alive._is_repeat("整理一下今天的心情", ["去 B 站看看新番"]))

    def test_common_two_chars_are_not_repeat(self):
        # C-56：旧实现按单字重叠，两个不同任务共享「今天/的」就会误判重复。
        self.assertFalse(
            alive._is_repeat("整理一下今天的心情", ["去 B 站看看今天的新番"])
        )

    def test_empty_recent_is_not_repeat(self):
        self.assertFalse(alive._is_repeat("随便做点什么", []))


class DedupTest(unittest.TestCase):
    def setUp(self):
        alive._owner_msg_seen.clear()

    def test_same_message_within_window_is_duplicate(self):
        self.assertFalse(alive._owner_msg_is_duplicate("u1", "在吗", now=1000.0))
        self.assertTrue(alive._owner_msg_is_duplicate("u1", "在吗", now=1001.0))
        self.assertTrue(alive._owner_msg_is_duplicate("u1", "在吗", now=1059.0))

    def test_same_message_after_window_is_fresh(self):
        self.assertFalse(alive._owner_msg_is_duplicate("u1", "在吗", now=1000.0))
        self.assertFalse(
            alive._owner_msg_is_duplicate(
                "u1", "在吗", now=1000.0 + alive.OWNER_DEDUP_WINDOW_S + 1
            )
        )

    def test_different_sender_not_duplicate(self):
        self.assertFalse(alive._owner_msg_is_duplicate("u1", "在吗", now=1000.0))
        self.assertFalse(alive._owner_msg_is_duplicate("u2", "在吗", now=1001.0))

    def test_different_text_not_duplicate(self):
        self.assertFalse(alive._owner_msg_is_duplicate("u1", "在吗", now=1000.0))
        self.assertFalse(alive._owner_msg_is_duplicate("u1", "在干嘛", now=1001.0))

    def test_window_is_not_too_short(self):
        """反例自检：窗口设成 1 秒的话，工具轮之间的间隔仍会重复记录。"""
        self.assertGreaterEqual(alive.OWNER_DEDUP_WINDOW_S, 30)

    def test_map_does_not_grow_forever(self):
        for i in range(300):
            alive._owner_msg_is_duplicate("u1", f"消息{i}", now=1000.0 + i * 10)
        self.assertLessEqual(len(alive._owner_msg_seen), 200)


if __name__ == "__main__":
    unittest.main()
