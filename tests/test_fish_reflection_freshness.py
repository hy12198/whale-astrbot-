"""X-6：fish_reflection 只把 48 小时内的精神/健康当「当前状态」。"""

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
PLUGIN = ROOT / "plugins" / "astrbot_plugin_fish_reflection" / "main.py"


def _load_plugin():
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
        spec = importlib.util.spec_from_file_location("fish_reflection_x6_test", PLUGIN)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for name in stubs:
            if name in saved:
                sys.modules[name] = saved[name]
            else:
                sys.modules.pop(name, None)
    return mod


fish = _load_plugin()


def _state(spirit_at, health_at=None, now=None):
    now = now if now is not None else int(time.time() * 1000)
    state = {
        "worldview": [{"text": "承诺要落到可验证的动作上。"}],
        "spirit": {"mood": "平静", "energy": 3, "stress": 2},
        "health": {"score": 60},
        "updatedAt": now,
    }
    if spirit_at is not None:
        state["spirit"]["at"] = spirit_at
    if health_at is not None:
        state["health"]["at"] = health_at
    return state


class BlockFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.now = int(time.time() * 1000)
        self.fresh = self.now - 60 * 60 * 1000
        self.stale = self.now - 5 * 86400 * 1000

    def test_fresh_state_is_shown(self):
        block = fish._block(_state(self.fresh, self.fresh), now_ms=self.now)
        self.assertIn("精神状态：平静", block)
        self.assertIn("健康慢均线：60/100", block)

    def test_stale_state_is_omitted_but_worldview_remains(self):
        block = fish._block(_state(self.stale, self.stale), now_ms=self.now)
        self.assertIn("【鱼从鲸鲸经历里沉淀出的原则", block)
        self.assertIn("承诺要落到可验证的动作上。", block)
        self.assertNotIn("精神状态：", block)
        self.assertNotIn("健康慢均线：", block)

    def test_only_fresh_field_is_shown(self):
        block = fish._block(_state(self.fresh, self.stale), now_ms=self.now)
        self.assertIn("精神状态：", block)
        self.assertNotIn("健康慢均线：", block)

    def test_missing_at_is_not_current(self):
        block = fish._block(_state(None, None), now_ms=self.now)
        self.assertNotIn("精神状态：", block)
        self.assertNotIn("健康慢均线：", block)

    def test_inject_reflection_hook_uses_gate(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "fish_reflection.json"
            path.write_text(
                json.dumps(
                    {"tables": {"self": {"state": _state(self.stale, self.stale)}}},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            with patch.object(fish, "STATE_FILE", path):
                inst = fish.Main(None)
                req = types.SimpleNamespace(system_prompt="")
                asyncio.run(inst.inject_reflection(types.SimpleNamespace(), req))
            self.assertIn("【鱼从鲸鲸经历里沉淀出的原则", req.system_prompt)
            self.assertNotIn("精神状态：", req.system_prompt)
            self.assertNotIn("健康慢均线：", req.system_prompt)

    def test_group_turn_is_skipped(self):
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!group:1"
        )
        req = types.SimpleNamespace(system_prompt="SYS")
        asyncio.run(
            fish.Main.__new__(fish.Main).inject_reflection(ev, req)
        )
        self.assertEqual(req.system_prompt, "SYS")


if __name__ == "__main__":
    unittest.main()
