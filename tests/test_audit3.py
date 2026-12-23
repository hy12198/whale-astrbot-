"""C-52 剩余插件审计：主人门禁、隐私隔离、版本链、去重、年度重写、UTC 统计。"""

import asyncio
import base64
import importlib.util
import json
import sqlite3
import sys
import time
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image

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


def _diary_file_db(path):
    con = sqlite3.connect(path)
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
    plugin_index = (
        root
        / "AstrBot"
        / "data"
        / "plugins"
        / "astrbot_plugin_whale_sticker"
        / "data"
        / "stickers"
        / ".auto-index.json"
    )
    plugin_index.parent.mkdir(parents=True)
    mem.mkdir(parents=True)
    roots = (root, mem)
    assert capability._read_allowed(root / "docs" / "a.md", roots)
    assert capability._read_allowed(plugin_index, roots)
    assert not capability._read_allowed(root / ".api-key", roots)
    assert not capability._read_allowed(root / ".glm-key", roots)
    assert not capability._read_allowed(root / ".token", roots)
    assert not capability._read_allowed(root / "AstrBot" / "data" / "cmd_config.json", roots)
    assert not capability._read_allowed(root / "AstrBot" / "data" / "data_v4.db", roots)
    assert not capability._read_allowed(root / "AstrBot" / "data" / "plugins.json", roots)
    assert not capability._read_allowed(root / "AstrBot" / "data" / "plugins" / "p" / "data" / "logs" / "x.log", roots)
    assert not capability._read_allowed(root / "AstrBot" / "data" / "plugins" / "p" / "data" / ".api-key", roots)
    assert not capability._read_allowed(root / "state" / "x.json", roots)
    assert not capability._read_allowed(tmp_path / "outside.md", roots)
    assert capability._read_allowed(mem / "记忆卡.md", roots)


def test_cap_file_read_repo_secret_paths_rejected():
    assert not capability._read_allowed(Path(r"D:\whale-astrbot\.api-key"))
    assert not capability._read_allowed(Path(r"D:\whale-astrbot\AstrBot\data\cmd_config.json"))
    assert capability._read_allowed(Path(r"D:\whale-astrbot\docs\工作计划.md"))
    assert capability._read_allowed(
        Path(
            r"D:\whale-astrbot\AstrBot\data\plugins"
            r"\astrbot_plugin_whale_sticker\data\stickers\.auto-index.json"
        )
    )


def test_cap_image_view_owner_encodes_and_describes(tmp_path, monkeypatch):
    img = tmp_path / "pixel.png"
    Image.new("RGBA", (16, 16), (255, 0, 0, 128)).save(img)
    monkeypatch.setattr(capability, "_READ_ROOTS", (tmp_path,))
    monkeypatch.setattr(capability, "_describe_local_image", lambda target, prompt: "测试描述")
    inst = capability.Main.__new__(capability.Main)
    out = asyncio.run(
        inst.cap_image_view(_ev(capability.MASTER_WXID), str(img), "测试")
    )
    assert "测试描述" in out
    assert img.name in out
    # helper 的编码路径也走一遍：透明图应能转成 JPEG
    encoded = capability._encode_local_image(img)
    assert base64.b64decode(encoded).startswith(b"\xff\xd8")


def test_cap_image_view_requires_owner_and_image_path(tmp_path, monkeypatch):
    img = tmp_path / "pixel.png"
    Image.new("RGB", (16, 16), (0, 0, 255)).save(img)
    monkeypatch.setattr(capability, "_READ_ROOTS", (tmp_path,))
    inst = capability.Main.__new__(capability.Main)
    out = asyncio.run(inst.cap_image_view(_ev("stranger"), str(img), ""))
    assert "只对主人开放" in out
    txt = tmp_path / "a.txt"
    txt.write_text("x", encoding="utf-8")
    out = asyncio.run(inst.cap_image_view(_ev(capability.MASTER_WXID), str(txt), ""))
    assert "不是支持的图片格式" in out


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


# ---------- C-57：whale_diary 过滤口径 / 群聊隐私 ----------


def test_owner_session_predicate_is_precise():
    base = "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"
    assert diary._is_owner_session(base + "wechat:private:wxid_c5jpthmgpy6222")
    assert diary._is_owner_session("wechat:private:wxid_c5jpthmgpy6222")
    assert diary._is_owner_session("migrated:wxid_c5jpthmgpy6222")
    assert not diary._is_owner_session(base + "care:1797901232")
    assert not diary._is_owner_session(base + "ask_1797850388_78130")
    assert not diary._is_owner_session(base + "wechat:private:perf_test")
    assert not diary._is_owner_session(
        "webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1"
    )


def test_record_turn_ignores_care_and_group_sessions():
    con = _diary_con()
    inst = diary.Main.__new__(diary.Main)
    inst.con = con

    class Ev:
        def __init__(self, session):
            self.unified_msg_origin = session

        def get_extra(self, k):
            return None

        def get_message_str(self):
            return "主人说的"

        def get_result(self):
            return types.SimpleNamespace(get_plain_text=lambda: "回复")

        def get_sender_id(self):
            return diary.MASTER_WXID

    base = "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"
    for session in (
        base + "care:1797901232",
        base + "ask_1797850388_78130",
        base + "wechat:private:perf_test",
        "webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1",
    ):
        asyncio.run(inst.record_turn(Ev(session)))
    assert con.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0] == 0
    asyncio.run(inst.record_turn(Ev(base + "wechat:private:wxid_c5jpthmgpy6222")))
    assert con.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0] == 1


def test_diary_injection_filters_internal_sessions():
    con = _diary_con()
    today = time.strftime("%Y-%m-%d")
    base = "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"
    rows = [
        (base + "wechat:private:wxid_c5jpthmgpy6222", "主人真正说的话", 9.0),
        (base + "care:1797901232", "（这是你主动发起的对话，不是对方先说话。）", 9.0),
        (base + "ask_1797850388_78130", "测试探针问句", 9.0),
    ]
    for i, (session, msg, total) in enumerate(rows):
        con.execute(
            "INSERT INTO memory_units VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"m{i}", 1000 + i, session, today, msg, "r", "{}", "{}", total, "chat"),
        )
    inst = diary.Main.__new__(diary.Main)
    inst.con = con
    req = types.SimpleNamespace(prompt="你好", system_prompt="PRE")
    asyncio.run(inst.inject_diary(_ev(diary.MASTER_WXID), req))
    assert "主人真正说的话" in req.system_prompt
    assert "主动发起的对话" not in req.system_prompt
    assert "测试探针问句" not in req.system_prompt


def test_inject_diary_skips_group_chat():
    con = _diary_con()
    today = time.strftime("%Y-%m-%d")
    con.execute("INSERT INTO diary_entries VALUES (?,?,1)", (today, "今天的秘密日记"))
    inst = diary.Main.__new__(diary.Main)
    inst.con = con
    ev = types.SimpleNamespace(
        get_sender_id=lambda: diary.MASTER_WXID,
        unified_msg_origin="webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1",
        plain_result=lambda t: t,
    )
    req = types.SimpleNamespace(prompt="今天日记", system_prompt="PRE")
    asyncio.run(inst.inject_diary(ev, req))
    assert req.system_prompt == "PRE"


def test_diary_command_rejected_in_group():
    inst = diary.Main.__new__(diary.Main)
    ev = types.SimpleNamespace(
        get_sender_id=lambda: diary.MASTER_WXID,
        unified_msg_origin="webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1",
        plain_result=lambda t: t,
    )
    out = _collect(inst.diary(ev, ""))
    assert "只对主人" in "".join(map(str, out))


def test_diary_command_accepts_explicit_date():
    inst = diary.Main.__new__(diary.Main)
    called = []

    async def fake_write(day=None):
        called.append(day)
        return "补写的"

    inst._write_diary = fake_write
    out = _collect(inst.diary(_ev(diary.MASTER_WXID), "2020-01-01"))
    assert called == ["2020-01-01"]
    assert "补写的" in "".join(map(str, out))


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


# ---------- C-56：whale_alive 审计后续 ----------


def test_alive_llm_tools_require_master(monkeypatch):
    inst = alive.Main.__new__(alive.Main)
    calls = []
    monkeypatch.setattr(
        alive.wake, "set_wake", lambda *a, **k: calls.append("wake") or {"note": "ok"}
    )
    monkeypatch.setattr(
        alive.wake,
        "set_rhythm",
        lambda *a, **k: calls.append("rhythm") or {"note": "ok"},
    )
    stranger = _ev("wxid_stranger")
    assert "只对主人" in asyncio.run(inst.set_wake(stranger, "2 小时后"))
    assert "只对主人" in asyncio.run(inst.set_rhythm(stranger, gap_hours="2"))
    assert calls == []
    master = _ev(alive.MASTER_WXID)
    assert asyncio.run(inst.set_wake(master, "2 小时后")) == "ok"
    assert asyncio.run(inst.set_rhythm(master, gap_hours="2")) == "ok"
    assert calls == ["wake", "rhythm"]


def test_live_skips_alarm_while_busy_and_marks_last_live(monkeypatch):
    inst = alive.Main.__new__(alive.Main)
    inst._running = True
    inst._decision = None
    inst._timeline_rows_read = 0
    inst._live_tool_calls = []
    state = {"deepWakes": {}, "lastLiveAt": 0}
    monkeypatch.setattr(alive, "_today", lambda: "2026-12-23")
    monkeypatch.setattr(alive, "_state", lambda: state)
    monkeypatch.setattr(alive, "_save_state", lambda *a, **k: None)
    consumed = []
    monkeypatch.setattr(
        alive.wake,
        "consume_alarm",
        lambda *a, **k: consumed.append(1) or {"at": 1, "why": "", "madeAt": 0},
    )
    assert asyncio.run(inst._live(trigger="alarm")) == (False, "")
    assert consumed == []
    inst._running = False

    async def fake_inner(*a, **k):
        return True, "做了"

    monkeypatch.setattr(inst, "_live_inner", fake_inner, raising=False)
    monkeypatch.setattr(alive, "_append_wake_log", lambda *a, **k: None)
    monkeypatch.setattr(alive.timeline, "append_entry", lambda *a, **k: None)
    assert asyncio.run(inst._live(trigger="alarm")) == (True, "做了")
    assert consumed == [1]
    assert state["lastLiveAt"] > 0


def test_live_restores_alarm_when_inner_fails(monkeypatch):
    inst = alive.Main.__new__(alive.Main)
    inst._running = False
    inst._decision = None
    inst._timeline_rows_read = 0
    inst._live_tool_calls = []
    state = {"deepWakes": {}, "lastLiveAt": 0}
    info = {"at": 123, "why": "到点了", "madeAt": 1}
    restored = []
    monkeypatch.setattr(alive, "_today", lambda: "2026-12-23")
    monkeypatch.setattr(alive, "_state", lambda: state)
    monkeypatch.setattr(alive, "_save_state", lambda *a, **k: None)
    monkeypatch.setattr(alive, "_append_wake_log", lambda *a, **k: None)
    monkeypatch.setattr(alive.timeline, "append_entry", lambda *a, **k: None)
    monkeypatch.setattr(alive.wake, "consume_alarm", lambda *a, **k: info)
    monkeypatch.setattr(alive.wake, "restore_alarm", lambda i: restored.append(i))

    async def fail_inner(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(inst, "_live_inner", fail_inner, raising=False)
    with pytest.raises(RuntimeError):
        asyncio.run(inst._live(trigger="alarm"))
    assert restored == [info]
    assert inst._running is False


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


# ---------- C-59：其余 memory_units 读者也按 owner 私聊过滤 ----------

_BASE = "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"


def _insert_memory(con, rows):
    con.executemany(
        "INSERT INTO memory_units VALUES (?,?,?,?,?,?,?,?,?,?)", rows
    )
    con.commit()


def test_alive_memory_queries_filter_owner_sessions(tmp_path, monkeypatch):
    db = tmp_path / "memory.db"
    con = _diary_file_db(db)
    now = int(time.time() * 1000)
    _insert_memory(con, [
        ("o", now - 2 * 3600 * 1000, _BASE + "wechat:private:wxid_c5jpthmgpy6222",
         "2026-12-23", "主人记得鲸鱼的事", "嗯", "", "", 1.0, "chat"),
        ("c", now, _BASE + "care:1", "2026-12-23", "internal care 鲸鱼", "我", "", "", 1.0, "care"),
        ("a", now, _BASE + "ask_1", "2026-12-23", "ask 鲸鱼", "我", "", "", 1.0, "ask"),
        ("t", now, _BASE + "wechat:private:perf_test", "2026-12-23", "test 鲸鱼", "我", "", "", 1.0, "test"),
    ])
    con.close()
    monkeypatch.setattr(alive, "DIARY_DB", db)
    hits = alive._memory_hits("鲸鱼")
    assert "主人记得鲸鱼的事" in hits
    assert "internal care" not in hits
    assert "ask 鲸鱼" not in hits
    assert "test 鲸鱼" not in hits
    assert alive._owner_spoke_within(30) is False
    con = sqlite3.connect(db)
    con.execute("UPDATE memory_units SET at=? WHERE id='o'", (now,))
    con.commit()
    con.close()
    assert alive._owner_spoke_within(30) is True


def test_whale_self_material_filters_internal_sessions(tmp_path, monkeypatch):
    db = tmp_path / "memory.db"
    con = _diary_file_db(db)
    today = time.strftime("%Y-%m-%d")
    now = int(time.time() * 1000)
    _insert_memory(con, [
        ("o", now, _BASE + "wechat:private:wxid_c5jpthmgpy6222", today,
         "主人高分记忆", "回", "", "", 9.0, "chat"),
        ("c", now, _BASE + "care:1", today, "内部提示高分", "我", "", "", 10.0, "care"),
        ("a", now, _BASE + "ask_1", today, "探针高分", "我", "", "", 9.0, "ask"),
        ("t", now, _BASE + "test:1", today, "测试高分", "我", "", "", 9.0, "test"),
    ])
    con.close()
    monkeypatch.setattr(whale_self, "DIARY_DB", db)
    inst = whale_self.Main.__new__(whale_self.Main)
    inst.self_data = {}
    text = inst._material()
    assert "主人高分记忆" in text
    assert "内部提示高分" not in text
    assert "探针高分" not in text
    assert "测试高分" not in text


def test_dashboard_memory_count_filters_internal_sessions(tmp_path, monkeypatch):
    db = tmp_path / "memory.db"
    con = _diary_file_db(db)
    today = time.strftime("%Y-%m-%d")
    now = int(time.time() * 1000)
    _insert_memory(con, [
        ("o", now, _BASE + "wechat:private:wxid_c5jpthmgpy6222", today,
         "主人", "回", "", "", 1.0, "chat"),
        ("c", now, _BASE + "care:1", today, "内部", "我", "", "", 1.0, "care"),
        ("a", now, _BASE + "ask_1", today, "探针", "我", "", "", 1.0, "ask"),
    ])
    con.close()
    monkeypatch.setattr(dashboard, "DIARY_DB", db)
    for name in ("SELF", "EMOTION", "WANTS", "MISTAKES", "CARD", "OUT"):
        monkeypatch.setattr(dashboard, name, tmp_path / f"{name}.missing")
    monkeypatch.setattr(dashboard, "ASTRBOT_DB", tmp_path / "astrbot-missing.db")
    inst = dashboard.Main.__new__(dashboard.Main)
    text = inst._build()
    assert "记忆单元：1 条" in text


# ---------- C-61：日记关键词/向量检索也只认 owner 私聊 ----------


def test_diary_keyword_search_filters_owner_sessions():
    con = _diary_con()
    now = int(time.time() * 1000)
    _insert_memory(con, [
        ("o", now, _BASE + "wechat:private:wxid_c5jpthmgpy6222", "2026-12-23",
         "主人说鲸鱼", "好", "", "", 5.0, "chat"),
        ("c", now, _BASE + "care:1", "2026-12-23",
         "care 说鲸鱼", "我", "", "", 5.0, "care"),
        ("a", now, _BASE + "ask_1", "2026-12-23",
         "ask 说鲸鱼", "我", "", "", 5.0, "ask"),
    ])
    inst = diary.Main.__new__(diary.Main)
    inst.con = con
    text = str(inst._search_keyword("鲸鱼"))
    assert "主人说鲸鱼" in text
    assert "care 说鲸鱼" not in text
    assert "ask 说鲸鱼" not in text


def test_diary_vector_search_filters_owner_sessions(monkeypatch):
    import numpy as np

    con = _diary_con()
    con.execute(
        "CREATE TABLE memory_vectors (unit_id TEXT PRIMARY KEY, dim INTEGER,"
        " vec BLOB, updated_at TEXT)"
    )
    now = int(time.time() * 1000)
    _insert_memory(con, [
        ("o", now, _BASE + "wechat:private:wxid_c5jpthmgpy6222", "2026-12-23",
         "主人向量", "回", "", "", 1.0, "chat"),
        ("c", now, _BASE + "care:1", "2026-12-23",
         "care 向量", "我", "", "", 1.0, "care"),
    ])
    con.executemany(
        "INSERT INTO memory_vectors VALUES (?,?,?,?)",
        [
            ("o", 2, np.asarray([0.8, 0.6], dtype=np.float32).tobytes(), "t"),
            ("c", 2, np.asarray([1.0, 0.0], dtype=np.float32).tobytes(), "t"),
        ],
    )
    inst = diary.Main.__new__(diary.Main)
    inst.con = con
    monkeypatch.setattr(diary, "_embed_query", lambda q: [1.0, 0.0])
    text = str(inst._vector_hits("向量", limit=1))
    assert "主人向量" in text
    assert "care 向量" not in text


# ---------- C-62：群聊/陌生人不能更新主人私聊上下文 ----------


def test_alive_group_and_stranger_events_do_not_touch_owner_state(monkeypatch):
    inst = alive.Main.__new__(alive.Main)
    calls = []
    monkeypatch.setattr(alive, "_state", lambda: calls.append("state") or {})
    monkeypatch.setattr(alive, "_save_state", lambda st: calls.append("save"))
    group_ev = types.SimpleNamespace(
        unified_msg_origin="webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1",
        get_sender_id=lambda: alive.MASTER_WXID,
    )
    assert alive._is_group_event(group_ev) is True
    req = types.SimpleNamespace(system_prompt="SYS", prompt="hello")
    asyncio.run(inst.on_llm_request(group_ev, req))
    assert req.system_prompt == "SYS"
    assert calls == []
    stranger_ev = types.SimpleNamespace(
        unified_msg_origin=_BASE,
        get_sender_id=lambda: "wxid_stranger",
    )
    req2 = types.SimpleNamespace(system_prompt="SYS2", prompt="hello")
    asyncio.run(inst.on_llm_request(stranger_ev, req2))
    assert req2.system_prompt == "SYS2"
    assert calls == []


def test_alive_owner_private_event_updates_state_and_injects(monkeypatch):
    inst = alive.Main.__new__(alive.Main)
    inst._last_master_event = None
    owner_umo = _BASE + "wechat:private:wxid_c5jpthmgpy6222"
    state = {"lastUmo": "old", "lastLiveAt": 0}
    saved = []
    monkeypatch.setattr(alive, "_state", lambda: state)
    monkeypatch.setattr(alive, "_save_state", lambda st: saved.append(dict(st)))
    monkeypatch.setattr(alive.wake, "rhythm_summary", lambda: "作息摘要")
    appended = []
    monkeypatch.setattr(
        alive,
        "_append_owner_message",
        lambda text, sender="": appended.append((text, sender)),
    )
    monkeypatch.setattr(alive, "_read_draft", lambda day: "")
    monkeypatch.setattr(alive.timeline, "compress_day_for_chat", lambda **kw: "")
    monkeypatch.setattr(alive.timeline, "compress_for_chat", lambda **kw: "")
    ev = types.SimpleNamespace(
        unified_msg_origin=owner_umo,
        get_sender_id=lambda: alive.MASTER_WXID,
    )
    req = types.SimpleNamespace(system_prompt="SYS", prompt="hello")
    asyncio.run(inst.on_llm_request(ev, req))
    assert state["lastUmo"] == owner_umo
    assert saved and saved[0]["lastUmo"] == owner_umo
    assert appended == [("hello", alive.MASTER_WXID)]
    assert "作息摘要" in req.system_prompt
    assert inst._last_master_event is ev


def test_alive_probe_master_session_gets_injection_but_not_owner_state(monkeypatch):
    inst = alive.Main.__new__(alive.Main)
    inst._last_master_event = None
    owner_umo = _BASE + "wechat:private:wxid_c5jpthmgpy6222"
    probe_umo = _BASE + "v_mem_123"
    assert alive._is_owner_private_umo(owner_umo) is True
    assert alive._is_owner_private_umo(probe_umo) is False
    state = {"lastUmo": "old", "lastLiveAt": 0}
    saved = []
    appended = []
    monkeypatch.setattr(alive, "_state", lambda: state)
    monkeypatch.setattr(alive, "_save_state", lambda st: saved.append(dict(st)))
    monkeypatch.setattr(alive.wake, "rhythm_summary", lambda: "作息摘要")
    monkeypatch.setattr(
        alive,
        "_append_owner_message",
        lambda text, sender="": appended.append((text, sender)),
    )
    monkeypatch.setattr(alive, "_read_draft", lambda day: "")
    monkeypatch.setattr(alive.timeline, "compress_day_for_chat", lambda **kw: "")
    monkeypatch.setattr(alive.timeline, "compress_for_chat", lambda **kw: "")
    ev = types.SimpleNamespace(
        unified_msg_origin=probe_umo,
        get_sender_id=lambda: alive.MASTER_WXID,
    )
    req = types.SimpleNamespace(system_prompt="SYS", prompt="hello")
    asyncio.run(inst.on_llm_request(ev, req))
    assert state["lastUmo"] == "old"
    assert saved == []
    assert appended == []
    assert inst._last_master_event is None
    assert "作息摘要" in req.system_prompt


# ---------- C-63：群聊不注入主人私密内容 ----------


def test_group_private_injections_are_skipped():
    cases = [
        (xingxi, "inject_archive"),
        (circle, "inject_circle"),
        (capability, "inject_reminder_status"),
        (evolve, "inject_conflicts"),
        (evolve, "inject_narrative"),
        (evolve, "inject_corrections"),
        (whale_self, "inject_self"),
        (wants, "inject_wants"),
    ]
    for mod, name in cases:
        inst = mod.Main.__new__(mod.Main)
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1",
            get_sender_id=lambda m=mod: m.MASTER_WXID,
        )
        req = types.SimpleNamespace(system_prompt="SYS", prompt="hello")
        asyncio.run(getattr(inst, name)(ev, req))
        assert req.system_prompt == "SYS", name


def test_group_capability_confirm_gate_is_skipped():
    inst = capability.Main.__new__(capability.Main)
    umo = "webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1"
    inst.pending = {umo: {"at": time.time(), "action": "x", "summary": "y"}}
    ev = types.SimpleNamespace(
        unified_msg_origin=umo,
        get_sender_id=lambda: capability.MASTER_WXID,
    )
    req = types.SimpleNamespace(system_prompt="SYS", prompt="确认")
    asyncio.run(inst.confirm_gate(ev, req))
    assert req.system_prompt == "SYS"
    assert umo in inst.pending


def test_group_private_commands_are_rejected():
    cases = [
        (xingxi, "xingxi_cmd", ("",)),
        (circle, "circle_cmd", ("",)),
        (whale_self, "self_cmd", ("",)),
        (wants, "wants_cmd", ("",)),
        (evolve, "evolve_cmd", ("",)),
        (alive, "alive_cmd", ("",)),
        (dashboard, "whale", ()),
    ]
    for mod, name, args in cases:
        inst = mod.Main.__new__(mod.Main)
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1",
            get_sender_id=lambda m=mod: m.MASTER_WXID,
            plain_result=lambda t: t,
        )
        out = _collect(getattr(inst, name)(ev, *args))
        assert "只对主人" in "".join(map(str, out)), name


def test_evolve_auto_detectors_ignore_group():
    inst = evolve.Main.__new__(evolve.Main)
    inst._pending_choice = None
    ev = types.SimpleNamespace(
        unified_msg_origin="webchat:GroupMessage:webchat!wxid_c5jpthmgpy6222!group:1",
        get_sender_id=lambda: evolve.MASTER_WXID,
    )
    req = types.SimpleNamespace(prompt="A 还是 B？")
    asyncio.run(inst.note_choice_question(ev, req))
    assert inst._pending_choice is None
    asyncio.run(inst.resolve_choice(ev))
    asyncio.run(inst.detect_mistake(ev))
