"""Tests for the B站 share fish-bag gate and its second-API rewrite."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
VOICE_DIR = ROOT / "plugins" / "astrbot_plugin_voice_fastpath"
if str(VOICE_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_DIR))

import voice_mouth as vm
import voice_share as vs

GOOD_SHARE = (
    "刚刷到个短片，讲穷人写有钱和没钱怎么写，写穷那段全是绿铁皮门、"
    "三百米外的公厕、泡面剩的粉料包这种细节。"
)
GOOD_SHARE_WITH_URL = (
    "这个视频里讲“开口前停三秒”，但没说这三秒到底怎么数。 "
    "https://www.bilibili.com/video/BV1MkmUzREtw"
)
BAD_SHARE = (
    "今天刷到一个很有意思的视频，讲沟通技巧，有三个要点，首先别急，"
    "其次要听，最后再答，推荐大家看看，很有启发。"
)
GOOD_SHARE_SEQUENCE = "这个视频里说，先别急着开口，先听，最后再答。"
GOOD_SHARE_OPEN = "刚刷到一个讲沟通技巧的视频，里面说先别急着开口，听完再答。"
BAD_SHARE_2 = "这个视频讲得挺清楚，很有启发，值得一看，求指教。"
BAD_SHARE_3 = "建议你看这个视频，很有启发。"
BAD_SHARE_REWRITE_LEFTOVER = (
    "今天刷到一个很有意思的视频，讲沟通技巧，有三个要点，首先别急，"
    "其次要听，最后再答，推荐大家看看，很有启发。"
)


def _settings(*, share_rewrite: bool = True) -> dict:
    return {**vm.DEFAULT_SETTINGS, "share_rewrite": share_rewrite}


def test_share_gate_accepts_concrete_share_and_rejects_report_shape():
    settings = _settings()
    for good in (
        GOOD_SHARE,
        GOOD_SHARE_WITH_URL,
        GOOD_SHARE_SEQUENCE,
        GOOD_SHARE_OPEN,
    ):
        ok, reasons = vs.validate_share(good, settings)
        assert ok, (good, reasons)
    for bad in (BAD_SHARE, BAD_SHARE_2, BAD_SHARE_3):
        ok, reasons = vs.validate_share(bad, settings)
        assert not ok, (bad, reasons)


def test_share_rewrite_uses_thinking_disabled_and_returns_gated_text(monkeypatch):
    captured = {}

    async def fake_chat(
        settings, messages, *, max_tokens=None, temperature=None, thinking=None
    ):
        captured.update(
            {
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "thinking": thinking,
            }
        )
        return {
            "content": GOOD_SHARE,
            "latency_s": 0.5,
            "usage": {"prompt_tokens": 200, "completion_tokens": 20},
        }

    monkeypatch.setattr(vm, "chat_completion", fake_chat)
    result = asyncio.run(
        vs.rewrite_share(BAD_SHARE, bvid="BV1MkmUzREtw", settings=_settings())
    )
    assert result["ok"]
    assert result["text"] == GOOD_SHARE
    assert captured["thinking"] == {"type": "disabled"}
    assert captured["max_tokens"] == 240
    assert captured["messages"][0]["role"] == "system"
    assert "推荐大家" in captured["messages"][0]["content"]
    assert "【主脑分享草稿】" in captured["messages"][1]["content"]


def test_gate_or_rewrite_only_rewrites_flagged_shares(monkeypatch):
    monkeypatch.setattr(vs, "_append_log", lambda record: None)
    calls = []

    async def fake_rewrite(draft, *, bvid="", settings=None, feedback=""):
        calls.append((draft, bvid))
        return {
            "ok": True,
            "text": GOOD_SHARE,
            "reasons": [],
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(vs, "rewrite_share", fake_rewrite)
    settings = _settings()
    rewritten = asyncio.run(
        vs.gate_or_rewrite(BAD_SHARE, bvid="BV1MkmUzREtw", settings=settings)
    )
    assert rewritten["ok"] and rewritten["rewritten"]
    assert rewritten["stage"] == "rewritten"
    assert rewritten["text"] == GOOD_SHARE
    assert calls == [(BAD_SHARE, "BV1MkmUzREtw")]

    passed = asyncio.run(
        vs.gate_or_rewrite(GOOD_SHARE, bvid="BV1MkmUzREtw", settings=settings)
    )
    assert passed["ok"] and not passed["rewritten"]
    assert passed["stage"] == "draft_pass"
    assert len(calls) == 1


def test_share_rewrite_disabled_keeps_old_behavior(monkeypatch):
    monkeypatch.setattr(vs, "_append_log", lambda record: None)
    called = []

    async def fake_rewrite(*args, **kwargs):
        called.append(True)
        return {"ok": True, "text": "should not be used"}

    monkeypatch.setattr(vs, "rewrite_share", fake_rewrite)
    result = asyncio.run(
        vs.gate_or_rewrite(BAD_SHARE, settings=_settings(share_rewrite=False))
    )
    assert result["ok"]
    assert result["text"] == BAD_SHARE
    assert result["stage"] == "disabled"
    assert called == []


def test_share_gate_retries_with_feedback_after_report_leftover(monkeypatch):
    monkeypatch.setattr(vs, "_append_log", lambda record: None)
    calls = []

    async def fake_rewrite(draft, *, bvid="", settings=None, feedback=""):
        calls.append(feedback)
        if len(calls) == 1:
            return {
                "ok": False,
                "text": BAD_SHARE_REWRITE_LEFTOVER,
                "reasons": ["share_generic_open"],
                "latency_s": 0.5,
                "usage": {},
            }
        return {
            "ok": True,
            "text": GOOD_SHARE,
            "reasons": [],
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(vs, "rewrite_share", fake_rewrite)
    result = asyncio.run(vs.gate_or_rewrite(BAD_SHARE, settings=_settings()))
    assert result["ok"] and result["attempts"] == 2
    assert calls[0] == ""
    assert "空泛" in calls[1]
