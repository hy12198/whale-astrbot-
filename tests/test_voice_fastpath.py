"""Tests for the optional voice fast path (small second-API mouth)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import types
from datetime import date
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_voice_fastpath" / "main.py"
OWNER = "wxid_c5jpthmgpy6222"


class Plain:
    pass


class Image:
    pass


class _EventMessageType:
    PRIVATE_MESSAGE = "private"
    GROUP_MESSAGE = "group"
    ALL = "all"


def _stubs():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        EventMessageType = _EventMessageType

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
            "voice_fastpath_under_test", PLUGIN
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


fastpath = _load()
vm = fastpath.vm


class FakeEvent:
    def __init__(
        self,
        *,
        text: str = "在吗",
        sender: str = OWNER,
        group: str = "",
        components=None,
        umo: str = "webchat:FriendMessage:webchat!owner!wechat:private:owner",
    ):
        self.message_str = text
        self.sender = sender
        self.group = group
        self.components = components if components is not None else [Plain()]
        self.unified_msg_origin = umo
        self.call_llm = False
        self.extra = {}
        self.stopped = False
        self.result = None

    def is_stopped(self):
        return self.stopped

    def get_sender_id(self):
        return self.sender

    def get_group_id(self):
        return self.group

    def get_messages(self):
        return self.components

    def get_platform_id(self):
        return "webchat"

    def get_extra(self, key, default=None):
        return self.extra.get(key, default)

    def should_call_llm(self, flag):
        self.call_llm = bool(flag)

    def plain_result(self, text):
        return {"plain": text}

    def set_result(self, result):
        self.result = result

    def stop_event(self):
        self.stopped = True


class FakeManager:
    def __init__(self, history=None, cid: str = "cid-1"):
        self.cid = cid
        self.history = list(history or [])
        self.calls = []
        self.created = 0

    async def get_curr_conversation_id(self, umo):
        return self.cid

    async def new_conversation(self, umo, platform_id=None):
        self.created += 1
        self.cid = f"cid-created-{self.created}"
        self.history = []
        return self.cid

    async def get_conversation(self, umo, cid):
        if cid != self.cid:
            return None
        return SimpleNamespace(
            cid=cid,
            history=json.dumps(self.history, ensure_ascii=False),
        )

    async def add_message_pair(self, cid, user_message, assistant_message):
        self.calls.append((cid, user_message, assistant_message))
        self.history.extend([user_message, assistant_message])


def _plugin(tmp_path, monkeypatch, *, manager=None, **overrides):
    cfg = tmp_path / "voice_fastpath.json"
    settings = {
        "enabled": True,
        "prefix": True,
        "log_path": str(tmp_path / "voice_fastpath.jsonl"),
        "provider_source_id": "deepseek-responses",
        "api_base": "https://api.deepseek.com/beta",
        "model": "deepseek-flash",
        **overrides,
    }
    vm.save_settings(settings, cfg)
    monkeypatch.setenv("VOICE_FASTPATH_CONFIG", str(cfg))
    manager = manager or FakeManager()
    plugin = fastpath.Main(SimpleNamespace(conversation_manager=manager))
    return plugin, manager, settings


def _run(plugin, event):
    async def collect():
        return [item async for item in plugin.fast_mouth(event)]

    return asyncio.run(collect())


def _fast_reply():
    async def fake_complete(
        settings, text, contexts, *, category=None, system_prompt="", variant=None
    ):
        return {
            "ok": True,
            "text": "在，怎么了。",
            "category": category,
            "prefix": "在，",
            "latency_s": 0.42,
            "usage": {"prompt_tokens": 120, "completion_tokens": 8},
        }

    return fake_complete


def test_classify_allows_short_social_turns_only():
    allowed = {
        "在吗": "greet",
        "鲸鲸在吗？": "greet",
        "晚安": "greet",
        "你干嘛呢": "smalltalk",
        "想你了": "affection",
        "谢谢": "thanks",
        "嗯": "ack",
        "哈哈哈哈哈": "laugh",
        "今天好累": "emotion",
        # 2026-12-26 真机短句：主人喊「唉好累啊大肥鱼」时应进快路径。
        "唉好累啊大肥鱼": "emotion",
        "大肥鱼晚安": "greet",
        "大肥鱼在吗": "greet",
        "哎呀在吗": "greet",
    }
    for text, category in allowed.items():
        assert vm.classify(text) == category, text
    for text in (
        "帮我查一下",
        "你看过这个视频吗",
        "今天几号",
        "你昨天干嘛了",
        "你刚才在干嘛",
        "记得吗",
        "发个表情包",
        "为什么",
        "唉帮我查一下",
        # 2026-12-26 真实微信后续长消息：有任务/有上下文，继续走主脑。
        "今天玩得开心吗？我希望你每天都开开心心的诶大肥鱼",
        "copy 和 fixref 是干啥的，为啥一次都没用过",
        "还真是，我在上班前交给你的任务你都完成了吗？今天干啥了？",
        "你现在现有的自己的小工具箱里有啥？",
    ):
        assert vm.classify(text) is None, text


def test_prefix_and_prompt_hints():
    assert vm.choose_prefix("greet", "在吗", variant=0).startswith("在")
    assert vm.choose_prefix("greet", "晚安", variant=0).startswith("晚安")
    today_text = date.today().isoformat()
    prompt = vm.build_system_prompt(
        f"【时间锚点】\n现在：08:30（Asia/Shanghai）\n今天：{today_text}\n\n"
        "【当前情绪：平静（有点 0.30，已持续 3.7 小时）】"
    )
    assert "现在：08:30（Asia/Shanghai）" in prompt
    assert today_text in prompt
    assert "当前情绪：平静" in prompt


def test_local_gate_rejects_report_and_memory_shapes():
    for text in (
        "首先，你要先休息。其次，别想太多。",
        "我这边已经处理好了，希望你满意。",
        "我看了你发的视频，讲得不错。",
        "这个这个这个这个",
    ):
        ok, reasons = vm.validate_reply(text)
        assert not ok, (text, reasons)
    assert vm.validate_reply("在，怎么了。")[0]
    assert vm.validate_reply("行，去吧。路上小心。")[0]


def test_fast_hook_replies_with_result_and_persists_pair(tmp_path, monkeypatch):
    manager = FakeManager(
        history=[
            {"role": "user", "content": "上一句"},
            {"role": "assistant", "content": "上一答"},
        ]
    )
    plugin, manager, _ = _plugin(tmp_path, monkeypatch, manager=manager)
    captured = {}

    async def fake_complete(
        settings, text, contexts, *, category=None, system_prompt="", variant=None
    ):
        captured["contexts"] = contexts
        captured["category"] = category
        return {
            "ok": True,
            "text": "在，怎么了。",
            "category": category,
            "prefix": "在，",
            "latency_s": 0.42,
            "usage": {"prompt_tokens": 120, "completion_tokens": 8},
        }

    monkeypatch.setattr(vm, "complete", fake_complete)
    event = FakeEvent(text="在吗")
    got = _run(plugin, event)
    assert got == [{"plain": "在，怎么了。"}]
    assert event.call_llm is True
    assert captured["contexts"] == manager.history[:2]
    assert captured["category"] == "greet"
    assert manager.calls == [
        (
            "cid-1",
            {"role": "user", "content": "在吗"},
            {"role": "assistant", "content": "在，怎么了。"},
        )
    ]


def test_ack_after_pending_task_question_stays_on_main(tmp_path, monkeypatch):
    assert vm.context_needs_main(
        [{"role": "assistant", "content": "要我帮你看一下吗？"}], "ack"
    )
    assert not vm.context_needs_main(
        [{"role": "assistant", "content": "行，去吧。路上小心。"}], "ack"
    )
    manager = FakeManager(
        history=[{"role": "assistant", "content": "要我帮你看一下吗？"}]
    )
    plugin, manager, _ = _plugin(tmp_path, monkeypatch, manager=manager)
    called = []

    async def fake_complete(*args, **kwargs):
        called.append(True)
        return {"text": "好，知道了。"}

    monkeypatch.setattr(vm, "complete", fake_complete)
    event = FakeEvent(text="好")
    assert _run(plugin, event) == []
    assert event.call_llm is False
    assert called == []
    assert manager.calls == []


def test_disabled_stranger_group_media_task_and_command_stay_on_main(
    tmp_path, monkeypatch
):
    cases = [
        ({"enabled": False}, FakeEvent(text="在吗")),
        ({"enabled": True}, FakeEvent(text="在吗", sender="stranger")),
        ({"enabled": True}, FakeEvent(text="在吗", group="g1")),
        ({"enabled": True}, FakeEvent(text="在吗", components=[Image()])),
        ({"enabled": True}, FakeEvent(text="帮我查一下")),
        ({"enabled": True}, FakeEvent(text="/voicefast on")),
    ]
    for overrides, event in cases:
        plugin, manager, _ = _plugin(tmp_path, monkeypatch, **overrides)
        called = []

        async def fake_complete(*args, _called=called, **kwargs):
            _called.append(True)
            return {"text": "在，怎么了。", "category": "greet", "prefix": "在，"}

        monkeypatch.setattr(vm, "complete", fake_complete)
        got = _run(plugin, event)
        assert got == [], overrides
        assert event.call_llm is False, overrides
        assert called == [], overrides
        assert manager.calls == []


def test_gate_reject_and_error_fall_back_to_main(tmp_path, monkeypatch):
    plugin, manager, _ = _plugin(tmp_path, monkeypatch)

    async def bad_reply(*args, **kwargs):
        return {"text": "首先，你要先休息。", "category": "greet", "prefix": ""}

    monkeypatch.setattr(vm, "complete", bad_reply)
    event = FakeEvent(text="在吗")
    assert _run(plugin, event) == []
    assert event.call_llm is False
    assert manager.calls == []

    async def boom(*args, **kwargs):
        raise vm.MouthError("HTTP 400: prefix not supported")

    monkeypatch.setattr(vm, "complete", boom)
    event2 = FakeEvent(text="在吗")
    assert _run(plugin, event2) == []
    assert event2.call_llm is False
    assert manager.calls == []


def test_voicefast_command_toggles_config(tmp_path, monkeypatch):
    plugin, _manager, _ = _plugin(tmp_path, monkeypatch)
    event = FakeEvent(text="/voicefast off")

    async def collect(args):
        return [item async for item in plugin.voicefast(event, args)]

    got = asyncio.run(collect("off"))
    assert got == [{"plain": "快速嘴：关（下一句起生效）"}]
    assert vm.load_settings(plugin._config_path)["enabled"] is False

    got = asyncio.run(collect("comment on"))
    assert got == [{"plain": "评论鱼八股门禁：开"}]
    assert vm.load_settings(plugin._config_path)["comment_rewrite"] is True

    got = asyncio.run(collect("share on"))
    assert got == [{"plain": "分享鱼八股门禁：开"}]
    assert vm.load_settings(plugin._config_path)["share_rewrite"] is True

    got = asyncio.run(collect("care on"))
    assert got == [{"plain": "搭话鱼八股门禁：开"}]
    assert vm.load_settings(plugin._config_path)["care_rewrite"] is True

    status = asyncio.run(collect(""))
    assert status and "评论门禁：开" in status[0]["plain"]
    assert "分享门禁：开" in status[0]["plain"]
    assert "搭话门禁：开" in status[0]["plain"]


def test_complete_uses_beta_prefix_payload(monkeypatch):
    calls = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {"content": "怎么了。"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 4,
                    "completion_tokens_details": {"reasoning_tokens": 0},
                },
            }

    def fake_post(url, *, headers=None, json=None, timeout=None):
        calls["url"] = url
        calls["headers"] = headers
        calls["payload"] = json
        calls["timeout"] = timeout
        return _Resp()

    monkeypatch.setattr(vm, "_provider_key", lambda settings: "test-key")
    monkeypatch.setattr(vm.requests, "post", fake_post)
    settings = {
        **vm.DEFAULT_SETTINGS,
        "enabled": True,
        "prefix": True,
        "api_base": "https://api.deepseek.com/beta",
        "model": "deepseek-flash",
    }
    result = asyncio.run(
        vm.complete(
            settings,
            "在吗",
            [],
            category="greet",
            system_prompt="",
            variant=0,
        )
    )
    assert calls["url"] == "https://api.deepseek.com/beta/chat/completions"
    assert calls["payload"]["messages"][-1] == {
        "role": "assistant",
        "content": "在，",
        "prefix": True,
    }
    assert result["text"] == "在，怎么了。"
    assert result["usage"]["completion_tokens"] == 4


def test_recent_messages_filter_tools_and_sticker_tags():
    contexts = [
        {"role": "system", "content": "big injected system prompt"},
        {"role": "user", "content": "之前说的事"},
        {"role": "assistant", "content": "[[sticker:开心/图.jpg]]嗯"},
        {"role": "assistant", "tool_calls": [{"id": "1"}]},
        {"role": "user", "content": "在吗"},
    ]
    got = vm.recent_messages(contexts, limit=4, current_text="在吗")
    assert got == [
        {"role": "user", "content": "之前说的事"},
        {"role": "assistant", "content": "嗯"},
    ]
