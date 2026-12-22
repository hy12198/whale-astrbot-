"""C-56：whale_evolve 周记/月记按周期跑一次，错过窗口补跑一次。"""

import asyncio
import importlib.util
import json
import sqlite3
import sys
import time
import types
from datetime import datetime
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_evolve" / "main.py"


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
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
    )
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


def _load():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_evolve_schedule", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ev = _load()


def _main(tmp_path, monkeypatch, calls=None, weekly_files=(), monthly_files=()):
    calls = calls if calls is not None else []
    weekly = tmp_path / "weekly"
    monthly = tmp_path / "monthly"
    weekly.mkdir(parents=True, exist_ok=True)
    monthly.mkdir(parents=True, exist_ok=True)
    for name in weekly_files:
        (weekly / name).write_text(json.dumps({"text": "x"}), encoding="utf-8")
    for name in monthly_files:
        (monthly / name).write_text(json.dumps({"text": "x"}), encoding="utf-8")
    monkeypatch.setattr(ev, "WEEKLY", weekly)
    monkeypatch.setattr(ev, "MONTHLY", monthly)
    monkeypatch.setattr(ev, "EVOLVE_STATE", tmp_path / "schedule.json")

    async def fake_conflicts():
        calls.append("conflicts")
        return []

    async def fake_weekly():
        calls.append("weekly")
        return "w"

    async def fake_monthly():
        calls.append("monthly")
        return "m"

    m = ev.Main.__new__(ev.Main)
    m._conflicts = fake_conflicts
    m._weekly = fake_weekly
    m._monthly = fake_monthly
    return m, calls


def test_weekly_runs_once_inside_window(tmp_path, monkeypatch):
    m, calls = _main(
        tmp_path, monkeypatch, weekly_files=("2026-12-13.json",),
        monthly_files=("2026-12.json",),
    )
    # 12-20 是周日；21:50 与 21:55 两次 tick 只该跑一遍
    asyncio.run(m._tick(datetime(2026, 12, 20, 21, 50)))
    asyncio.run(m._tick(datetime(2026, 12, 20, 21, 55)))
    assert calls.count("conflicts") == 1
    assert calls.count("weekly") == 1
    assert calls.count("monthly") == 0


def test_missed_window_is_caught_up_once(tmp_path, monkeypatch):
    m, calls = _main(
        tmp_path, monkeypatch, weekly_files=("2026-12-13.json",),
        monthly_files=("2026-12.json",),
    )
    # 周日 21:50 窗口没跑（进程不在）；周二 08:00 起来补跑一次
    asyncio.run(m._tick(datetime(2026, 12, 22, 8, 0)))
    asyncio.run(m._tick(datetime(2026, 12, 22, 8, 5)))
    assert calls.count("conflicts") == 1
    assert calls.count("weekly") == 1


def test_existing_weekly_file_means_that_week_already_ran(tmp_path, monkeypatch):
    m, calls = _main(
        tmp_path, monkeypatch, weekly_files=("2026-12-20.json",),
        monthly_files=("2026-12.json",),
    )
    asyncio.run(m._tick(datetime(2026, 12, 20, 21, 50)))
    assert calls == []


def test_first_enable_without_files_sets_baseline_no_backfill(tmp_path, monkeypatch):
    m, calls = _main(tmp_path, monkeypatch)
    asyncio.run(m._tick(datetime(2026, 12, 23, 12, 0)))  # 周三
    assert calls == []
    state = json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8"))
    assert state["weekly"] == "2026-12-20"
    assert state["monthly"] == "2026-12-01"


def test_monthly_runs_once_and_after_reset(tmp_path, monkeypatch):
    m, calls = _main(
        tmp_path, monkeypatch, weekly_files=("2026-12-20.json",),
        monthly_files=("2026-12.json",),
    )
    # 1 月 1 日 21:50：月记到点，周记也该补上一周（12-27 周记不存在）
    asyncio.run(m._tick(datetime(2027, 1, 1, 21, 50)))
    asyncio.run(m._tick(datetime(2027, 1, 1, 21, 55)))
    assert calls.count("monthly") == 1
    assert calls.count("weekly") == 1


def test_corrupt_state_falls_back_without_crashing(tmp_path, monkeypatch):
    m, calls = _main(tmp_path, monkeypatch)
    (tmp_path / "schedule.json").write_text('["oops"]', encoding="utf-8")
    asyncio.run(m._tick(datetime(2026, 12, 23, 12, 0)))
    assert calls == []
    state = json.loads((tmp_path / "schedule.json").read_text(encoding="utf-8"))
    assert isinstance(state, dict)


def test_slots_are_stable_before_and_after_due_time():
    assert ev._weekly_slot(datetime(2026, 12, 20, 21, 49)) == "2026-12-13"
    assert ev._weekly_slot(datetime(2026, 12, 20, 21, 50)) == "2026-12-20"
    assert ev._weekly_slot(datetime(2026, 12, 22, 8, 0)) == "2026-12-20"
    assert ev._monthly_slot(datetime(2027, 1, 1, 21, 49)) == "2026-12-01"


def test_recent_lines_only_counts_owner_private_sessions(tmp_path, monkeypatch):
    """C-58：周记/月记/一致性检验不能把 care/ask/测试内部会话当成主人对话。"""
    db = tmp_path / "memory.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE memory_units (id TEXT, at INTEGER, session TEXT, day TEXT,"
        " user_msg TEXT, reply TEXT)"
    )
    now = int(time.time() * 1000)
    base = "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"
    rows = [
        ("o", now, base + "wechat:private:wxid_c5jpthmgpy6222", "2026-12-23",
         "主人真正说的话", "回复"),
        ("c", now, base + "care:1", "2026-12-23",
         "（这是你主动发起的对话，不是对方先说话。）", "我"),
        ("a", now, base + "ask_123", "2026-12-23", "测试探针问句", "我"),
        ("t", now, base + "wechat:private:perf_test", "2026-12-23", "性能测试", "我"),
        ("m", now, "migrated:wxid_c5jpthmgpy6222", "2026-12-23", "迁移旧对话", "我"),
    ]
    con.executemany("INSERT INTO memory_units VALUES (?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    monkeypatch.setattr(ev, "DIARY_DB", db)
    inst = ev.Main.__new__(ev.Main)
    text = inst._recent_lines(7, 40)
    assert "主人真正说的话" in text
    assert "迁移旧对话" in text
    assert "主动发起的对话" not in text
    assert "测试探针问句" not in text
    assert "性能测试" not in text
    assert ev._monthly_slot(datetime(2027, 1, 1, 21, 50)) == "2027-01-01"
