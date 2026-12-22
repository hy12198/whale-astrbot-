"""C-57：关系词重叠时不能重复计数（女朋友 ≠ 朋友；妈妈 ≠ 两个妈）。"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_circle" / "main.py"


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
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }.items():
        sys.modules[name] = mod


def _load():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_circle_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_long_relation_wins():
    mod = _load()
    assert mod._extract("我女朋友") == [("女朋友", "女朋友")]
    assert mod._extract("我男朋友") == [("男朋友", "男朋友")]


def test_same_relation_counted_once_per_message():
    mod = _load()
    assert mod._extract("我妈妈") == [("妈", "妈")]
    assert mod._extract("我妈和我妈") == [("妈", "妈")]


def test_distinct_relations_kept():
    mod = _load()
    got = mod._extract("我老板和同事")
    assert ("老板", "老板") in got
    assert ("同事", "同事") in got
    assert len(got) == 2
