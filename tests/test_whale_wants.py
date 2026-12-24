"""C-1: wish success must be real; missing tools become tool_need, not done."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_wants" / "main.py"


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
    log = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        error=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    api.logger = log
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
        sys.modules.setdefault(name, mod)


def _load():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_wants_c1", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wants = _load()


@pytest.fixture
def files(tmp_path, monkeypatch):
    p = tmp_path / "wants.json"
    monkeypatch.setattr(wants, "WANTS_FILE", p)
    monkeypatch.setattr(wants, "DIARY_ARCHIVE", tmp_path / "diary")
    monkeypatch.setattr(wants, "DIARY_DB", tmp_path / "memory.db")
    monkeypatch.setattr(wants, "TOOLBOX_DIR", tmp_path / "toolbox")
    return p


class Ev:
    unified_msg_origin = "webchat:FriendMessage:u1"
    message_str = ""

    def get_sender_id(self):
        return "wxid_c5jpthmgpy6222"

    def plain_result(self, text):
        return text


def _main(items, context=None):
    m = wants.Main(context or types.SimpleNamespace())
    m.data = {"items": items}
    m._last_master_event = None
    return m


def test_video_homepage_does_not_mark_done(files, monkeypatch):
    """C-72：具体视频心愿不再打开匿名首页；没有主人会话上下文就等，不假完成。"""
    main = _main(
        [
            {
                "id": "w_test",
                "text": "看完一个想看的视频",
                "status": "want",
            }
        ]
    )

    def fake_browser(args, timeout=150):
        raise AssertionError("B站视频心愿不应该再回落去打开首页")

    monkeypatch.setattr(wants, "_run_browser", fake_browser)
    asyncio.run(main._do_one_inner())
    item = main.data["items"][0]
    assert item["status"] == "want"
    assert "doneAt" not in item
    assert "主人会话" in item["lastError"]


def test_video_wish_uses_bili_tool_loop_when_master_event(files, monkeypatch):
    main = _main(
        [{"id": "w_test", "text": "看完一个想看的视频", "status": "want"}]
    )
    main._last_master_event = object()
    calls = []

    async def fake_bili(item, event=None):
        calls.append((item.get("id"), event))

    monkeypatch.setattr(main, "_do_bili_wish", fake_bili)
    asyncio.run(main._do_one_inner())
    assert calls and calls[0][0] == "w_test"
    assert main.data["items"][0]["status"] == "want"


def test_search_failure_does_not_mark_done(files, monkeypatch):
    main = _main(
        [
            {
                "id": "w_test",
                "text": "我想搞明白一个搜索引擎的问题",
                "status": "want",
            }
        ]
    )
    monkeypatch.setattr(wants, "_search_web", lambda q: "搜索失败：网络错误")
    asyncio.run(main._do_one_inner())
    item = main.data["items"][0]
    assert item["status"] == "blocked"
    assert "doneAt" not in item


def test_model_summary_saying_not_done_is_not_done(files, monkeypatch):
    class FakeContext:
        async def get_current_chat_provider_id(self, umo):
            return "p"

        async def llm_generate(self, **kwargs):
            return types.SimpleNamespace(
                completion_text="这次还是没太弄明白，只查到一点边角料。"
            )

    main = _main(
        [
            {
                "id": "w_test",
                "text": "我想搞明白一个搜索引擎的问题",
                "status": "want",
            }
        ],
        context=FakeContext(),
    )
    monkeypatch.setattr(wants, "_search_web", lambda q: "- 一条搜索结果")
    asyncio.run(main._do_one_inner())
    item = main.data["items"][0]
    assert item["status"] == "blocked"
    assert "doneAt" not in item


def test_missing_tool_wish_becomes_tool_need(files, monkeypatch):
    main = _main(
        [
            {
                "id": "w_timer",
                "text": "我想试试回话前默数三秒，看能不能不抢着接话。",
                "status": "want",
            }
        ]
    )
    main._last_master_event = object()
    calls = []

    async def fake_tool_need(item, event=None):
        calls.append((item, event))

    monkeypatch.setattr(main, "_do_tool_need", fake_tool_need)
    asyncio.run(main._do_one_inner())
    item = main.data["items"][0]
    assert item["status"] == "tool_need"
    assert "doneAt" not in item
    assert calls


def test_no_master_event_keeps_tool_need_pending(files, monkeypatch):
    main = _main(
        [
            {
                "id": "w_timer",
                "text": "我想试试回话前默数三秒，看能不能不抢着接话。",
                "status": "want",
            }
        ]
    )
    calls = []

    async def fake_tool_need(item, event=None):
        calls.append((item, event))

    monkeypatch.setattr(main, "_do_tool_need", fake_tool_need)
    asyncio.run(main._do_one_inner())
    item = main.data["items"][0]
    assert item["status"] == "tool_need"
    assert calls == []
    assert "doneAt" not in item


def test_repeated_tool_need_errors_block_not_done(files):
    main = _main([{"id": "w_timer", "status": "tool_need"}])
    item = main.data["items"][0]
    for i in range(3):
        main._tool_need_error(item, f"boom-{i}")
    assert item["status"] == "blocked"
    assert item["attempts"] == 3
    assert "doneAt" not in item


def test_inject_marks_tool_need_for_agent(files):
    main = _main(
        [
            {"text": "回话前停三秒", "status": "tool_need"},
            {"text": "已经做完", "status": "done", "result": "做完了"},
        ]
    )
    req = types.SimpleNamespace(system_prompt="")
    ev = Ev()
    asyncio.run(main.inject_wants(ev, req))
    assert "[缺工具]" in req.system_prompt
    assert "make_tool" in req.system_prompt
    assert main._last_master_event is ev
