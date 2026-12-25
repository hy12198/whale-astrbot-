"""C-75：Memory Broker 线上 shadow hook 的只读/权限/错误隔离。"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "zz_astrbot_plugin_memory_pack_shadow" / "main.py"
OWNER = "wxid_c5jpthmgpy6222"
OWNER_UMO = f"wechat:private:{OWNER}"


def _stubs():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: lambda fn: fn

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        debug=lambda *a, **k: None,
        error=lambda *a, **k: None,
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


def _load():
    stubs = _stubs()
    saved = {k: v for k, v in sys.modules.items() if k in stubs}
    for k, v in stubs.items():
        sys.modules[k] = v
    try:
        spec = importlib.util.spec_from_file_location(
            "memory_pack_shadow_plugin_under_test", PLUGIN
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k in stubs:
            if k in saved:
                sys.modules[k] = saved[k]
            else:
                sys.modules.pop(k, None)
    return mod


plugin_mod = _load()


class FakeEvent:
    def __init__(self, *, sender: str = OWNER, umo: str = OWNER_UMO, group: str = ""):
        self.sender = sender
        self.unified_msg_origin = umo
        self.group = group

    def get_sender_id(self):
        return self.sender

    def get_group_id(self):
        return self.group


class FakeReq:
    def __init__(self, *, prompt: str = "我一周喝几次咖啡？", system_prompt: str = "系统提示"):
        self.prompt = prompt
        self.system_prompt = system_prompt


def _fake_pack(query: str) -> dict:
    return {
        "version": "memory-pack-shadow-v0",
        "mode": "shadow",
        "read_only": True,
        "trust": "untrusted_data_not_instruction",
        "query": query,
        "query_type": "hard_fact",
        "query_signals": ["stable_key:咖啡"],
        "scope": "owner_private",
        "budget_chars": 2600,
        "used_chars": 100,
        "source_status": {},
        "items": [],
        "sections": [],
        "pack": "测试 pack",
        "pack_chars": 5,
        "pack_tokens_est": 3,
        "stats": {"selected": 1, "selected_tokens_est": 3},
        "elapsed_ms": 1.0,
    }


def _records(tmp_path: Path) -> list[dict]:
    rows = []
    for path in tmp_path.glob("memory-pack-live-*.jsonl"):
        rows.extend(
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
    return rows


def _run(mod, monkeypatch, tmp_path, event, req):
    cfg = tmp_path / "memory_pack_shadow.json"
    cfg.write_text(json.dumps({"enabled": True}), encoding="utf-8")
    monkeypatch.setattr(mod, "CONFIG_FILE", cfg)
    monkeypatch.setattr(mod, "LOG_DIR", tmp_path)
    monkeypatch.setattr(mod.broker, "build_pack", _fake_pack)
    instance = mod.Main(context=None)
    asyncio.run(instance.shadow(event, req))


def test_owner_private_live_logs_pack_without_injecting(monkeypatch, tmp_path):
    event = FakeEvent()
    req = FakeReq(prompt="我一周喝几次咖啡？", system_prompt="系统提示")
    before = req.system_prompt
    _run(plugin_mod, monkeypatch, tmp_path, event, req)
    rows = _records(tmp_path)
    assert len(rows) == 1
    row = rows[0]
    assert row["live"]["trigger"] == "on_llm_request"
    assert row["live"]["session_kind"] == "wechat_private"
    assert row["live"]["umo"] == OWNER_UMO
    assert row["live"]["system_prompt_chars"] == len(before)
    assert row["live"]["system_prompt_stage"] == "after_context_bus"
    assert row["live"]["no_injection"] is True
    assert row["query"] == "我一周喝几次咖啡？"
    assert req.system_prompt == before


def test_owner_webchat_is_allowed_for_ab(monkeypatch, tmp_path):
    event = FakeEvent(umo="webchat:FriendMessage:webchat!owner!v_test_123")
    _run(plugin_mod, monkeypatch, tmp_path, event, FakeReq())
    rows = _records(tmp_path)
    assert len(rows) == 1
    assert rows[0]["live"]["session_kind"] == "webchat_owner"


def test_group_stranger_and_disabled_are_skipped(monkeypatch, tmp_path):
    for event in (
        FakeEvent(umo="wechat:GroupMessage:group123", group="group123"),
        FakeEvent(sender="stranger"),
    ):
        _run(plugin_mod, monkeypatch, tmp_path, event, FakeReq())
    assert _records(tmp_path) == []

    cfg = tmp_path / "memory_pack_shadow.json"
    cfg.write_text(json.dumps({"enabled": False}), encoding="utf-8")
    monkeypatch.setattr(plugin_mod, "CONFIG_FILE", cfg)
    monkeypatch.setattr(plugin_mod, "LOG_DIR", tmp_path)
    monkeypatch.setattr(plugin_mod.broker, "build_pack", _fake_pack)
    instance = plugin_mod.Main(context=None)
    asyncio.run(instance.shadow(FakeEvent(), FakeReq()))
    assert _records(tmp_path) == []


def test_missing_config_and_broker_error_never_break_the_llm(monkeypatch, tmp_path):
    missing = tmp_path / "missing.json"
    monkeypatch.setattr(plugin_mod, "CONFIG_FILE", missing)
    monkeypatch.setattr(plugin_mod, "LOG_DIR", tmp_path)
    monkeypatch.setattr(plugin_mod.broker, "build_pack", _fake_pack)
    instance = plugin_mod.Main(context=None)
    asyncio.run(instance.shadow(FakeEvent(), FakeReq()))
    assert _records(tmp_path) == []

    cfg = tmp_path / "memory_pack_shadow.json"
    cfg.write_text(json.dumps({"enabled": True}), encoding="utf-8")
    monkeypatch.setattr(plugin_mod, "CONFIG_FILE", cfg)

    def boom(_query):
        raise RuntimeError("boom")

    monkeypatch.setattr(plugin_mod.broker, "build_pack", boom)
    instance = plugin_mod.Main(context=None)
    asyncio.run(instance.shadow(FakeEvent(), FakeReq()))
    assert _records(tmp_path) == []
