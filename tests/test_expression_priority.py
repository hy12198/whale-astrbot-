"""X-9：时间/语气多层的优先级声明。

- 绝对时间只由 time_sense 回答。
- fish_tone 的时段/说话习惯只是补充，不覆盖基础人设、当前情绪、自我习惯。
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
TIME_PLUGIN = ROOT / "plugins" / "astrbot_plugin_time_sense" / "main.py"
TONE_PLUGIN = ROOT / "plugins" / "astrbot_plugin_fish_tone" / "main.py"


def _stubs():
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
    return {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }


def _load(path: Path, name: str):
    stubs = _stubs()
    saved = {k: v for k, v in sys.modules.items() if k in stubs}
    for k, v in stubs.items():
        sys.modules[k] = v
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k in stubs:
            if k in saved:
                sys.modules[k] = saved[k]
            else:
                sys.modules.pop(k, None)
    return mod


time_sense = _load(TIME_PLUGIN, "time_sense_x9_test")
fish_tone = _load(TONE_PLUGIN, "fish_tone_x9_test")


class ExpressionPriorityTest(unittest.TestCase):
    def test_time_anchor_is_declared_authoritative(self):
        text = time_sense.anchor()
        self.assertIn("判断「现在」以本段为唯一权威", text)
        self.assertIn("其他块里的日期", text)

    def test_tone_rules_keep_priority_notes(self):
        req = types.SimpleNamespace(system_prompt="")
        asyncio.run(fish_tone.Main(None).inject_tone(types.SimpleNamespace(), req))
        self.assertIn("【说话的松弛】", req.system_prompt)
        self.assertIn("【现在这个时段的你】", req.system_prompt)
        self.assertIn("不覆盖基础人设", req.system_prompt)
        self.assertIn("具体日期/时间以【时间锚点】为准", req.system_prompt)
        self.assertIn("以更具体的为准", req.system_prompt)


if __name__ == "__main__":
    unittest.main()
