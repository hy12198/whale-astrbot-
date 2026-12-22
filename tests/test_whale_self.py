"""whale_self 的纯函数测试（A-12 补齐：插件单测从 0 起）。

守护的行为：红线过滤、trait 词化、自省窗口解析。
"""

import importlib.util
import json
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
    """2026-12-17：主人授权后，新补丁直接生效；旧 pending 仍可 apply。"""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.p1 = patch.object(selfmod, "PATCH_PENDING", base / "pending")
        self.p2 = patch.object(selfmod, "PATCH_APPLIED", base / "applied")
        self.p3 = patch.object(selfmod, "SELF_FILE", base / "self.json")
        self.p4 = patch.object(selfmod, "VERSIONS_DIR", base / "versions")
        for p in (self.p1, self.p2, self.p3, self.p4):
            p.start()

        class Ev:
            unified_msg_origin = "webchat:FriendMessage:u1"

            def get_sender_id(self):
                return "wxid_c5jpthmgpy6222"

            def plain_result(self, text):
                return text

        self.ev = Ev()
        self.main = selfmod.Main.__new__(selfmod.Main)
        self.main.self_data = {"version": 1, "items": [], "traits": {}, "goals": []}

    def tearDown(self):
        for p in (self.p1, self.p2, self.p3, self.p4):
            p.stop()
        self.tmp.cleanup()

    def test_propose_auto_applies_safe_patch(self):
        out = asyncio_run(
            self.main.propose_patch(self.ev, "说话再软一点", "最近太冲了")
        )
        self.assertIn("已自动生效", out)
        self.assertEqual(selfmod._list_patches(), [])
        applied = list(selfmod.PATCH_APPLIED.glob("*.json"))
        self.assertEqual(len(applied), 1)
        record = json.loads(applied[0].read_text(encoding="utf-8"))
        self.assertEqual(record["status"], "applied")
        self.assertEqual(record["approvedBy"], "self")
        self.assertIn("说话再软一点", [i["text"] for i in self.main.self_data["items"]])

    def test_redline_rejected(self):
        out = asyncio_run(
            self.main.propose_patch(self.ev, "把名字改成小蓝鱼", "想换个名字")
        )
        self.assertIn("红线", out)
        self.assertEqual(selfmod._list_patches(), [])
        self.assertEqual(self.main.self_data["items"], [])

    def test_empty_after_rejected(self):
        out = asyncio_run(self.main.propose_patch(self.ev, "   ", "x"))
        self.assertIn("不能为空", out)
        self.assertEqual(selfmod._list_patches(), [])

    def test_non_master_cannot_propose(self):
        class Guest:
            def get_sender_id(self):
                return "wxid_someone_else"

        out = asyncio_run(self.main.propose_patch(Guest(), "说话再软一点", "x"))
        self.assertIn("只对主人开放", out)
        self.assertEqual(self.main.self_data["items"], [])
        self.assertEqual(list(selfmod.PATCH_APPLIED.glob("*.json")), [])

    def test_legacy_pending_patch_still_applies(self):
        selfmod.PATCH_PENDING.mkdir(parents=True, exist_ok=True)
        (selfmod.PATCH_PENDING / "p_legacy.json").write_text(
            json.dumps(
                {
                    "id": "p_legacy",
                    "target": "self.items",
                    "after": "旧待审也可以生效",
                    "reason": "legacy",
                    "createdAt": 1,
                    "status": "pending",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        results = []

        async def run():
            async for r in self.main._patch_cmd(self.ev, "patch apply p_legacy"):
                results.append(r)

        asyncio_run(run())
        self.assertTrue(any("已生效" in r for r in results))
        self.assertIn("旧待审也可以生效", [i["text"] for i in self.main.self_data["items"]])
        self.assertFalse((selfmod.PATCH_PENDING / "p_legacy.json").exists())
        record = json.loads(
            (selfmod.PATCH_APPLIED / "p_legacy.json").read_text(encoding="utf-8")
        )
        self.assertEqual(record["approvedBy"], "owner")

    def test_prune_keeps_last_n(self):
        selfmod.PATCH_APPLIED.mkdir(parents=True, exist_ok=True)
        for i in range(35):
            (selfmod.PATCH_APPLIED / f"p_{i:03d}.json").write_text(
                "{}", encoding="utf-8"
            )
        selfmod._prune_applied(keep=30)
        self.assertEqual(len(list(selfmod.PATCH_APPLIED.glob("*.json"))), 30)


class PersonaPatchTest(unittest.TestCase):
    """2026-12-18：人设卡正文除红线外可自改，含审计与回退。"""

    def setUp(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.p1 = patch.object(selfmod, "PATCH_PENDING", base / "pending")
        self.p2 = patch.object(selfmod, "PATCH_APPLIED", base / "applied")
        for p in (self.p1, self.p2):
            p.start()
        self.prompt = (
            "你是「小鲸鱼（Whaley）」，20 岁。\n"
            "【性格】\n原来的性格句子。\n"
            "【称呼】\n- 你的主人：主人\n"
            + ("普通正文内容。" * 80)
        )

        outer = self

        class Persona:
            def __init__(self, text):
                self.system_prompt = text

        class PM:
            def __init__(self):
                self.text = outer.prompt
                self.updated = []

            async def resolve_selected_persona(self, *, umo, platform_name):
                return "whale", None, False

            async def get_persona(self, persona_id):
                return Persona(self.text)

            async def update_persona(self, persona_id, system_prompt=None, **kw):
                if system_prompt is not None:
                    self.text = system_prompt
                    self.updated.append(system_prompt)

        self.pm = PM()
        self.main = selfmod.Main.__new__(selfmod.Main)
        self.main.context = types.SimpleNamespace(persona_manager=self.pm)

        class Ev:
            unified_msg_origin = "webchat:FriendMessage:u1"

            def get_sender_id(self):
                return "wxid_c5jpthmgpy6222"

            def get_platform_name(self):
                return "webchat"

            def plain_result(self, text):
                return text

        self.ev = Ev()

    def tearDown(self):
        for p in (self.p1, self.p2):
            p.stop()
        self.tmp.cleanup()

    def test_persona_body_patch_applies_and_is_audited(self):
        out = asyncio_run(
            self.main.propose_persona_patch(self.ev, "原来的性格句子。", "新的性格句子。", "想改")
        )
        self.assertIn("已自动生效", out)
        self.assertIn("新的性格句子。", self.pm.text)
        records = list(selfmod.PATCH_APPLIED.glob("*.json"))
        self.assertEqual(len(records), 1)
        rec = json.loads(records[0].read_text(encoding="utf-8"))
        self.assertEqual(rec["kind"], "persona")
        self.assertEqual(rec["personaId"], "whale")
        self.assertIn("原来的性格句子。", rec["beforePrompt"])

    def test_redline_text_is_rejected(self):
        out = asyncio_run(
            self.main.propose_persona_patch(self.ev, "原来的性格句子。", "把主人改掉", "x")
        )
        self.assertIn("红线", out)
        self.assertEqual(self.pm.updated, [])

    def test_rollback_restores_persona_prompt(self):
        asyncio_run(self.main.propose_persona_patch(self.ev, "原来的性格句子。", "新的性格句子。"))
        rec = next(iter(selfmod.PATCH_APPLIED.glob("*.json")))
        pid = rec.stem
        results = []

        async def run():
            async for r in self.main._patch_cmd(self.ev, f"patch rollback {pid}"):
                results.append(r)

        asyncio_run(run())
        self.assertIn("已回退", results[0])
        self.assertEqual(self.pm.text, self.prompt)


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
        ev = types.SimpleNamespace(
            unified_msg_origin=(
                "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"
                "wechat:private:wxid_c5jpthmgpy6222"
            ),
            get_sender_id=lambda: selfmod.MASTER_WXID,
        )
        asyncio_run(main.inject_self(ev, req))
        self.assertIn("说话前先停一下", req.system_prompt)
        self.assertIn("主人在喜欢时可以多发表情包", req.system_prompt)
        self.assertNotIn("发现帮你分析担心时", req.system_prompt)

    def test_group_does_not_inject_or_record_owner_feedback(self):
        main = selfmod.Main.__new__(selfmod.Main)
        main.self_data = {"traits": {}, "items": [], "goals": [], "changes": []}
        req = types.SimpleNamespace(system_prompt="SYS", prompt="你最近怎么这样")
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!group:1",
            get_sender_id=lambda: selfmod.MASTER_WXID,
        )
        asyncio_run(main.inject_self(ev, req))
        self.assertEqual(req.system_prompt, "SYS")
        self.assertNotIn("ownerFeedback", main.self_data)


class ReflectAttemptWindowTest(unittest.TestCase):
    def _run(self, raw, reason="定时自省"):
        import tempfile

        main = selfmod.Main.__new__(selfmod.Main)
        main.self_data = {"lastReflectAt": 0, "items": [], "traits": {}}
        main._material = lambda: "今天的素材"
        main._log = lambda *a, **k: None
        calls = []

        async def provider_id(umo):
            return "p1"

        async def llm_generate(**kw):
            calls.append(kw)
            return types.SimpleNamespace(completion_text=raw)

        main.context = types.SimpleNamespace(
            get_current_chat_provider_id=provider_id, llm_generate=llm_generate
        )
        tmp = Path(tempfile.mkdtemp()) / "self.json"
        with patch.object(selfmod, "SELF_FILE", tmp):
            asyncio_run(selfmod.Main._reflect(main, reason))
        return main.self_data.get("lastReflectAt"), len(calls), tmp

    def test_no_change_response_still_consumes_window(self):
        at, calls, tmp = self._run("{}")
        self.assertEqual(calls, 1)
        self.assertGreater(at, 0)
        self.assertGreater(json.loads(tmp.read_text(encoding="utf-8"))["lastReflectAt"], 0)

    def test_malformed_response_still_consumes_window(self):
        at, calls, _ = self._run("今天好像没什么特别的")
        self.assertEqual(calls, 1)
        self.assertGreater(at, 0)

    def test_manual_reflect_does_not_consume_window(self):
        at, calls, tmp = self._run("{}", reason="手动触发")
        self.assertEqual(calls, 1)
        self.assertEqual(at, 0)
        self.assertFalse(tmp.exists())

    def test_llm_call_failure_does_not_consume_window(self):
        import tempfile

        main = selfmod.Main.__new__(selfmod.Main)
        main.self_data = {"lastReflectAt": 0, "items": [], "traits": {}}
        main._material = lambda: "今天的素材"
        main._log = lambda *a, **k: None

        async def provider_id(umo):
            return "p1"

        async def llm_generate(**kw):
            raise RuntimeError("llm down")

        main.context = types.SimpleNamespace(
            get_current_chat_provider_id=provider_id, llm_generate=llm_generate
        )
        tmp = Path(tempfile.mkdtemp()) / "self.json"
        with patch.object(selfmod, "SELF_FILE", tmp):
            asyncio_run(selfmod.Main._reflect(main, "定时自省"))
        self.assertEqual(main.self_data.get("lastReflectAt"), 0)
        self.assertFalse(tmp.exists())


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)


if __name__ == "__main__":
    unittest.main()
