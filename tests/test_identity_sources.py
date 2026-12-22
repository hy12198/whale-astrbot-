"""X-7/X-8：身份/记忆唯一 owner 与最近状态时效的回归测试。

- 生日只由 whale_diary 的 stable-facts 负责，不再在记忆卡里重复。
- whale_state 不再产出旧 self 兜底；desire/comment/bili 三块仍保留。
- whale_state 的「最近」三块超过 7 天不注入（X-8）。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(r"D:\whale-astrbot")
STATE_PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_state" / "main.py"
CARD = Path(r"D:\DeepSeekHarness\memory\记忆卡.md")
STABLE = ROOT / "plugins" / "astrbot_plugin_whale_diary" / "stable-facts.json"


def _load_state_plugin():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: None, debug=lambda *a, **k: None
    )
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    pkg.api = api
    stubs = {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }
    saved = {name: mod for name, mod in sys.modules.items() if name in stubs}
    for name in stubs:
        sys.modules[name] = stubs[name]
    try:
        spec = importlib.util.spec_from_file_location("whale_state_x7_test", STATE_PLUGIN)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for name in stubs:
            if name in saved:
                sys.modules[name] = saved[name]
            else:
                sys.modules.pop(name, None)
    return mod


state_plugin = _load_state_plugin()


@unittest.skipUnless(
    CARD.exists() and STABLE.exists(), "记忆卡或稳定事实文件不在，跳过数据层用例"
)
class OwnershipDataTest(unittest.TestCase):
    def test_birthday_owned_only_by_stable_facts(self):
        card = CARD.read_text(encoding="utf-8")
        facts = json.loads(STABLE.read_text(encoding="utf-8")).get("facts") or []
        self.assertNotIn("我的生日", card)
        self.assertTrue(any("生日" in (f.get("keys") or []) for f in facts))

    def test_card_keeps_identity_and_owner_fields(self):
        card = CARD.read_text(encoding="utf-8")
        self.assertIn("名字：", card)
        self.assertIn("已绑定主人身份", card)


class WhaleStateBlockTest(unittest.TestCase):
    def test_group_does_not_inject(self):
        inst = state_plugin.Main.__new__(state_plugin.Main)
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1",
            get_sender_id=lambda: state_plugin.MASTER_WXID,
        )
        req = types.SimpleNamespace(system_prompt="SYS", prompt="hello")
        asyncio.run(inst.inject_state(ev, req))
        self.assertEqual(req.system_prompt, "SYS")

    def test_keeps_side_state_but_never_old_self_fallback(self):
        now = int(time.time() * 1000)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            desire = root / "desire.json"
            comments = root / "comment-feedback.json"
            bili = root / "bili-duty.json"
            desire.write_text(
                json.dumps(
                    {"lastText": "想问但没问出口的话", "lastAskedAt": now - 3600_000},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            comments.write_text(
                json.dumps(
                    {
                        "records": [
                            {
                                "title": "那条视频",
                                "preview": "评论有回音",
                                "lastCheckedAt": now - 3600_000,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            bili.write_text(
                json.dumps(
                    {
                        "lastVideoData": {"title": "最近看的视频", "why": "理由"},
                        "lastVideoAt": now - 3600_000,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with patch.object(state_plugin, "DESIRE_FILE", desire), patch.object(
                state_plugin, "COMMENT_FILE", comments
            ), patch.object(state_plugin, "BILI_FILE", bili):
                block = state_plugin.Main.__new__(state_plugin.Main)._block()
            self.assertIn("【最近想问没问出口的】", block)
            self.assertIn("【你评论过的东西有回音】", block)
            self.assertIn("【最近看的视频】", block)
            self.assertNotIn("【你自己长出来的部分】", block)


class WhaleStateFreshnessTest(unittest.TestCase):
    def _run(self, now, desire_at, comment_at, bili_at):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            desire = root / "desire.json"
            comments = root / "comment-feedback.json"
            bili = root / "bili-duty.json"
            desire.write_text(
                json.dumps(
                    {"lastText": "想问的话", "lastAskedAt": desire_at},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            comments.write_text(
                json.dumps(
                    {
                        "records": [
                            {
                                "title": "评论消息",
                                "preview": "有回音",
                                "lastCheckedAt": comment_at,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            bili.write_text(
                json.dumps(
                    {
                        "lastVideoData": {"title": "最近看的视频"},
                        "lastVideoAt": bili_at,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with patch.object(state_plugin, "DESIRE_FILE", desire), patch.object(
                state_plugin, "COMMENT_FILE", comments
            ), patch.object(state_plugin, "BILI_FILE", bili):
                return state_plugin.Main.__new__(state_plugin.Main)._block(now_ms=now)

    def test_fresh_side_state_is_included(self):
        now = int(time.time() * 1000)
        block = self._run(now, now - 3600_000, now - 3600_000, now - 3600_000)
        self.assertIn("【最近想问没问出口的】", block)
        self.assertIn("【你评论过的东西有回音】", block)
        self.assertIn("【最近看的视频】", block)

    def test_stale_side_state_is_omitted(self):
        now = int(time.time() * 1000)
        old = now - 10 * 86400 * 1000
        block = self._run(now, old, old, old)
        self.assertNotIn("【最近想问没问出口的】", block)
        self.assertNotIn("【你评论过的东西有回音】", block)
        self.assertNotIn("【最近看的视频】", block)

    def test_missing_timestamp_is_omitted(self):
        now = int(time.time() * 1000)
        block = self._run(now, None, None, None)
        self.assertNotIn("【最近想问没问出口的】", block)
        self.assertNotIn("【你评论过的东西有回音】", block)
        self.assertNotIn("【最近看的视频】", block)


if __name__ == "__main__":
    unittest.main()
