"""X-2：whale_truth 只保留事实（B 站次数/日记状态），不再重复标题和心愿。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_truth" / "main.py"


def _stub_astrbot() -> None:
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
    command = types.ModuleType("astrbot.core.star.filter.command")
    command.GreedyStr = str
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
        "astrbot.core": types.ModuleType("astrbot.core"),
        "astrbot.core.star": types.ModuleType("astrbot.core.star"),
        "astrbot.core.star.filter": types.ModuleType("astrbot.core.star.filter"),
        "astrbot.core.star.filter.command": command,
    }.items():
        sys.modules.setdefault(name, mod)


def _load():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("truth_x2_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


truth = _load()


class TruthInjectionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.today = time.strftime("%Y-%m-%d")
        self.now = int(time.time() * 1000)
        self.bili = self.root / "bili.json"
        self.wants = self.root / "wants.json"
        self.diary = self.root / "memory.db"
        self.bili.write_text(
            json.dumps(
                {
                    "rounds": [
                        {
                            "at": self.now,
                            "videos": [
                                {"title": "SECRET_BILI_TITLE_一只大肥鱼"},
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.wants.write_text(
            json.dumps(
                {
                    "items": [
                        {"text": "SECRET_WANT_A", "status": "want", "createdAt": self.now},
                        {
                            "text": "SECRET_WANT_B",
                            "status": "done",
                            "createdAt": self.now,
                            "doneAt": self.now,
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        con = sqlite3.connect(self.diary)
        con.execute(
            "CREATE TABLE diary_entries (day TEXT PRIMARY KEY, text TEXT, written_at INTEGER)"
        )
        con.execute(
            "INSERT INTO diary_entries VALUES (?, ?, ?)", (self.today, "x", self.now)
        )
        con.commit()
        con.close()
        self.event = types.SimpleNamespace()
        self.req = types.SimpleNamespace(prompt="你好", system_prompt="")

    def _run(self):
        inst = truth.Main(None)
        with patch.object(truth, "BILI_STATE", self.bili), patch.object(
            truth, "WANTS", self.wants
        ), patch.object(truth, "DIARY_DB", self.diary):
            asyncio.run(inst.inject_truth(self.event, self.req))
        return self.req.system_prompt

    def test_bili_titles_are_not_injected(self):
        prompt = self._run()
        self.assertIn("你今天真的刷了 1 次", prompt)
        self.assertIn("最近一次", prompt)
        self.assertNotIn("SECRET_BILI_TITLE", prompt)
        self.assertNotIn("刷到：", prompt)

    def test_group_turn_is_skipped(self):
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!group:1"
        )
        req = types.SimpleNamespace(prompt="你好", system_prompt="SYS")
        asyncio.run(truth.Main(None).inject_truth(ev, req))
        self.assertEqual(req.system_prompt, "SYS")

    def test_wish_lists_are_not_injected(self):
        prompt = self._run()
        self.assertNotIn("SECRET_WANT_A", prompt)
        self.assertNotIn("SECRET_WANT_B", prompt)
        self.assertNotIn("【还没做的心愿】", prompt)
        self.assertNotIn("【心愿：今天真的做完了】", prompt)

    def test_diary_status_still_injected(self):
        prompt = self._run()
        self.assertIn("【日记：今天已经写了", prompt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
