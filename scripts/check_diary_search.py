"""C3 验收：记忆检索窗口是否覆盖到 11-18（「一周两瓶」那天）。

用法：
    python scripts/check_diary_search.py "我一周喝几次咖啡？"

打印：窗口内行数、候选命中、命中的原文片段。
"""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
import types
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_diary" / "main.py"
DB = ROOT / "AstrBot" / "data" / "plugins" / "astrbot_plugin_whale_diary" / "data" / "memory.db"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    pkg.api = api
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }.items():
        sys.modules.setdefault(name, mod)


def load_plugin():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("diary_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    query = argv[0] if argv else "我一周喝几次咖啡？"

    con = sqlite3.connect(DB)
    total = con.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0]
    span = con.execute("SELECT MIN(day), MAX(day) FROM memory_units").fetchone()
    print(f"memory_units 共 {total} 行，覆盖 {span[0]} ~ {span[1]}")

    mod = load_plugin()
    inst = mod.Main.__new__(mod.Main)
    inst.con = con
    inst._last_hit = 0.0

    hits = inst._search(query, limit=8)
    print(f"\nquery={query!r} → 命中 {len(hits)} 条")
    for at, score, day, user_msg, matched in hits:
        print(f"  [{day} {score}] {(matched or user_msg)[:70]}")

    days = [h[2] for h in hits]
    print(f"\n11-18 在候选里：{'2026-11-18' in days}")
    has = any("两瓶" in (h[4] or "") for h in hits)
    print(f"命中片段含「两瓶」：{has}")
    return 0 if has else 1


if __name__ == "__main__":
    sys.exit(main())
