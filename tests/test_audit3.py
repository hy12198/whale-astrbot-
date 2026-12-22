"""C-52 剩余插件审计：主人门禁、隐私隔离、版本链、去重、年度重写、UTC 统计。"""

import asyncio
import importlib.util
import json
import sqlite3
import sys
import time
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(r"D:\whale-astrbot")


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
        debug=lambda *a, **k: None,
    )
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
        sys.modules[name] = mod


def _load(name, rel):
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location(name, ROOT / "plugins" / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


capability = _load("capability_c52", "astrbot_plugin_capability/main.py")
diary = _load("whale_diary_c52", "astrbot_plugin_whale_diary/main.py")
whale_self = _load("whale_self_c52", "astrbot_plugin_whale_self/main.py")
alive = _load("whale_alive_c52", "astrbot_plugin_whale_alive/main.py")
sticker = _load("sticker_c52", "astrbot_plugin_sticker_hunter/main.py")
xingxi = _load("xingxi_c52", "astrbot_plugin_xingxi/main.py")
dashboard = _load("dashboard_c52", "astrbot_plugin_whale_dashboard/main.py")
circle = _load("circle_c52", "astrbot_plugin_whale_circle/main.py")
evolve = _load("evolve_c52", "astrbot_plugin_whale_evolve/main.py")
wants = _load("wants_c52", "astrbot_plugin_whale_wants/main.py")


def _collect(agen):
    async def run():
        return [x async for x in agen]

    return asyncio.run(run())


def _ev(sender="wxid_stranger"):
    return types.SimpleNamespace(get_sender_id=lambda: sender, plain_result=lambda t: t)


def _diary_con():
    con = sqlite3.connect(":memory:")
    con.execute(
        "CREATE TABLE memory_units (id TEXT PRIMARY KEY, at INTEGER, session TEXT,"
        " day TEXT, user_msg TEXT, reply TEXT, faces TEXT, salience TEXT,"
        " total REAL, source TEXT)"
    )
    con.execute(
        "CREATE TABLE diary_entries (day TEXT PRIMARY KEY, text TEXT,"
        " written_at INTEGER)"
    )
    return con


# ---------- 1. capability 只读白名单 ----------


def test_cap_file_read_blocks_secrets_and_runtime_dirs(tmp_path):
    root = tmp_path / "repo"
    mem = tmp_path / "mem"
    (root / "docs").mkdir(parents=True)
    (root / "AstrBot" / "data").mkdir(parents=True)
    (root / "state").mkdir(parents=True)
    mem.mkdir(parents=True)
    roots = (root, mem)
    assert capability._read_allowed(root / "docs" / "a.md", roots)
    assert not capability._read_allowed(root / ".api-key", roots)
    assert not capability._read_allowed(root / ".glm-key", roots)
    assert not capability._read_allowed(root / ".token", roots)
    assert not capability._read_allowed(root / "AstrBot" / "data" / "cmd_config.json", roots)
    assert not capability._read_allowed(root / "state" / "x.json", roots)
    assert not capability._read_allowed(tmp_path / "outside.md", roots)
    assert capability._read_allowed(mem / "记忆卡.md", roots)


def test_cap_file_read_repo_secret_paths_rejected():
    assert not capability._read_allowed(Path(r"D:\whale-astrbot\.api-key"))
    assert not capability._read_allowed(Path(r"D:\whale-astrbot\AstrBot\data\cmd_config.json"))
    assert capability._read_allowed(Path(r"D:\whale-astrbot\docs\工作计划.md"))


# ---------- 2. whale_diary 发送者隔离 ----------


def test_diary_injection_requires_master():
    con = _diary_con()
    today = time.strftime("%Y-%m-%d")
    yesterday = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
    con.execute(
        "INSERT INTO memory_units VALUES ('a',1,'wechat:private:wxid_c5jpthmgpy6222',?,"
        " '秘密','嗯','{}','{}',9,'chat')",
        (today,),
    )
    con.execute("INSERT INTO diary_entries VALUES (?,?,1)", (yesterday, "昨天的秘密日记"))
    inst = diary.Main.__new__(diary.Main)
    inst.con = con
    req = types.SimpleNamespace(prompt="你好", system_prompt="PRE")
    asyncio.run(inst.inject_diary(_ev("wxid_stranger"), req))
    assert req.system_prompt == "PRE"
    asyncio.run(inst.inject_diary(_ev(diary.MASTER_WXID), req))
    assert "昨天的秘密日记" in req.system_prompt


def test_record_turn_ignores_strangers():
    con = _diary_con()
    inst = diary.Main.__new__(diary.Main)
    inst.con = con

    class Ev:
        unified_msg_origin = "wechat:private:wxid_stranger"

        def get_extra(self, k):
            return None

        def get_message_str(self):
            return "陌生人说的话"

        def get_result(self):
            return types.SimpleNamespace(get_plain_text=lambda: "回复")

        def get_sender_id(self):
            return "wxid_stranger"

    asyncio.run(inst.record_turn(Ev()))
    assert con.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0] == 0

    class EvMaster(Ev):
        unified_msg_origin = "wechat:private:wxid_c5jpthmgpy6222"

        def get_sender_id(self):
            return diary.MASTER_WXID

    asyncio.run(inst.record_turn(EvMaster()))
    assert con.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0] == 1


def test_companion_gap_only_counts_owner():
    con = _diary_con()
    today = time.strftime("%Y-%m-%d")
    con.execute(
        "INSERT INTO memory_units VALUES ('s',1,'wechat:private:wxid_stranger',?,"
        " 'hi','r','{}','{}',1,'chat')",
        (today,),
    )
    inst = diary.Main.__new__(diary.Main)
    inst.con = con
    assert "今天主人来过" not in inst._companion_gap(today)


def test_diary_command_requires_master():
    inst = diary.Main.__new__(diary.Main)
    out = _collect(inst.diary(_ev(), ""))
    assert "只对主人" in "".join(map(str, out))


# ---------- 3/5. whale_self 门禁与版本链 ----------


def test_self_command_requires_master():
    inst = whale_self.Main.__new__(whale_self.Main)
    inst.self_data = {"version": 3, "items": []}
    out = _collect(inst.self_cmd(_ev(), "rollback 1"))
    assert "只对主人" in "".join(map(str, out))
    assert inst.self_data["version"] == 3


def test_self_save_never_overwrites_existing_versions(tmp_path, monkeypatch):
    vdir = tmp_path / "versions"
    vdir.mkdir()
    for n in (1, 2, 3):
        (vdir / f"{n:04d}.json").write_text(json.dumps({"version": n}), encoding="utf-8")
    monkeypatch.setattr(whale_self, "VERSIONS_DIR", vdir)
    monkeypatch.setattr(whale_self, "SELF_FILE", tmp_path / "self.json")
    before = {n: (vdir / f"{n:04d}.json").read_text(encoding="utf-8") for n in (1, 2, 3)}
    inst = whale_self.Main.__new__(whale_self.Main)
    inst.self_data = {"version": 1, "items": []}
    inst._save(bump=True)
    assert inst.self_data["version"] == 4
    for n in (1, 2, 3):
        assert (vdir / f"{n:04d}.json").read_text(encoding="utf-8") == before[n]
    assert (vdir / "0004.json").exists()


# ---------- 4. whale_alive 门禁与深醒硬上限 ----------


def test_alive_command_requires_master(monkeypatch):
    inst = alive.Main.__new__(alive.Main)
    called = []

    async def fake_live(*a, **k):
        called.append(1)

    monkeypatch.setattr(inst, "_live", fake_live, raising=False)
    out = _collect(inst.alive_cmd(_ev(), ""))
    assert called == []
    assert "只对主人" in "".join(map(str, out))


def test_live_enforces_daily_cap_and_gap(monkeypatch):
    inst = alive.Main.__new__(alive.Main)
    inst._running = False
    inst._decision = None
    inst._timeline_rows_read = 0
    inst._live_tool_calls = []
    monkeypatch.setattr(alive, "_today", lambda: "2026-12-22")
    monkeypatch.setattr(alive, "_save_state", lambda *a, **k: None)
    called = []

    async def fake_inner(*a, **k):
        called.append(1)
        return True, "x"

    monkeypatch.setattr(inst, "_live_inner", fake_inner, raising=False)
    monkeypatch.setattr(
        alive, "_state", lambda: {"deepWakes": {"2026-12-22": 7}}
    )
    assert asyncio.run(inst._live()) == (False, "")
    assert called == []
    monkeypatch.setattr(
        alive,
        "_state",
        lambda: {
            "deepWakes": {"2026-12-22": 1},
            "lastLiveAt": int(time.time() * 1000) - 60 * 1000,
        },
    )
    assert asyncio.run(inst._live()) == (False, "")
    assert called == []


# ---------- 6. sticker_hunter 去重 ----------


def test_sticker_save_dedupes_same_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(sticker, "STICKER_DIR", tmp_path)
    monkeypatch.setattr(sticker, "_known_categories", lambda: {"x"})
    first = sticker._save(b"not-an-image", "x")
    second = sticker._save(b"not-an-image", "x")
    assert first and first.startswith("hunt-")
    assert second == ""


# ---------- 7. xingxi 年度重写按年判断 ----------


class _XingxiCtx:
    async def get_current_chat_provider_id(self, umo=""):
        return "p"

    async def llm_generate(self, chat_provider_id=None, prompt=None):
        return types.SimpleNamespace(completion_text="新卡内容")


def test_xingxi_rewrite_card_is_per_year(tmp_path, monkeypatch):
    monkeypatch.setattr(xingxi, "ARCHIVE", tmp_path)
    card = tmp_path / "记忆卡.md"
    card.write_text("# 记忆卡\n\n[重写 2025-01-01]\n", encoding="utf-8")
    inst = xingxi.Main.__new__(xingxi.Main)
    inst._cache = {}
    inst.context = _XingxiCtx()
    assert asyncio.run(inst._rewrite_card()) is True
    assert "新卡内容" in card.read_text(encoding="utf-8")
    inst._cache = {}  # _read 按 mtime 缓存；这里文件刚写完，清掉再看本年标记
    assert asyncio.run(inst._rewrite_card()) is False


# ---------- 8. whale_dashboard UTC/本地日期 ----------


def test_dashboard_counts_local_today_not_utc_day(tmp_path, monkeypatch):
    local_dt = datetime.now().replace(hour=0, minute=30, second=0, microsecond=0)
    utc_dt = local_dt.astimezone().astimezone(timezone.utc)
    if utc_dt.date() == local_dt.date():
        pytest.skip("本机时区与 UTC 同日，跨日用例不适用")
    db = tmp_path / "data_v4.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE chat_request_stats ("
        "id INTEGER PRIMARY KEY, created_at TEXT,"
        " token_input_other INTEGER, token_input_cached INTEGER, token_output INTEGER)"
    )
    con.execute(
        "INSERT INTO chat_request_stats (created_at, token_input_other,"
        " token_input_cached, token_output) VALUES (?,?,?,?)",
        (utc_dt.strftime("%Y-%m-%d %H:%M:%S.%f"), 100, 10, 5),
    )
    con.commit()
    con.close()
    monkeypatch.setattr(dashboard, "ASTRBOT_DB", db)
    for name in ("SELF", "EMOTION", "DIARY_DB", "WANTS", "MISTAKES", "CARD", "OUT"):
        monkeypatch.setattr(dashboard, name, tmp_path / f"{name}.missing")
    inst = dashboard.Main.__new__(dashboard.Main)
    text = inst._build()
    assert "今天烧的 token" in text
    assert "输入 100" in text


# ---------- 命令门禁（其余插件） ----------


def test_other_commands_require_master():
    cases = [
        (circle.Main.__new__(circle.Main), "circle_cmd", ()),
        (evolve.Main.__new__(evolve.Main), "evolve_cmd", ()),
        (xingxi.Main.__new__(xingxi.Main), "xingxi_cmd", ()),
        (wants.Main.__new__(wants.Main), "wants_cmd", ()),
        (dashboard.Main.__new__(dashboard.Main), "whale", ()),
        (whale_self.Main.__new__(whale_self.Main), "self_cmd", ()),
    ]
    for inst, attr, extra in cases:
        out = _collect(getattr(inst, attr)(_ev(), *extra))
        assert "只对主人" in "".join(map(str, out)), attr
