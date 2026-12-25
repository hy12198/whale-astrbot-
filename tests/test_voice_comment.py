"""Tests for the B站 comment fish-bag gate and its second-API rewrite."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
VOICE_DIR = ROOT / "plugins" / "astrbot_plugin_voice_fastpath"
if str(VOICE_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_DIR))

import voice_comment as vc
import voice_mouth as vm

FISH_A = (
    "三个框（情绪、事实、期待）画下来挺清楚，可画完到开口之间要不要留一拍停顿？"
    "停多久、怎么练，视频里好像没说，求补一个练习法。"
)
FISH_B = (
    "开口前先等一等这个我记住了。但这种“停一停”到底停多长？心里怎么数？"
    "要是一开口就被打断又怎么办？这点没讲到。"
)
FISH_C = (
    "开口前先停三秒，想想会不会被误解、会不会后悔——这句挺好。"
    "可是三秒心里怎么数？真到嘴边被打断又该怎么办？求指教。"
)
FISH_REWRITE_LEFTOVER = "开口前先停三秒这个说法挺好，可这三秒心里到底怎么数啊？"
BETTER = "画完框到开口那一下，你们就干等着吗？停多久啊。"
GOOD_ACTUAL = (
    "穷人的富贵全是编的，穷人的穷全是细节；上个月泡面剩的粉料包、窗外贴脸的对楼、"
    "300米外的公厕、网吧还能顺便洗个澡。这跟写富的时候堆数字真是两码事。"
)


def _settings(*, comment_rewrite: bool = True) -> dict:
    return {**vm.DEFAULT_SETTINGS, "comment_rewrite": comment_rewrite}


def test_gate_rejects_actual_fishbag_shape_and_accepts_concrete_comments():
    settings = _settings()
    for draft in (FISH_A, FISH_B, FISH_C, FISH_REWRITE_LEFTOVER):
        ok, reasons = vc.validate_comment(draft, settings)
        assert not ok, (draft, reasons)
    for good in (BETTER, GOOD_ACTUAL, "视频里没讲的是：停三秒到底怎么数。"):
        ok, reasons = vc.validate_comment(good, settings)
        assert ok, (good, reasons)


def test_rewrite_uses_thinking_disabled_and_returns_gated_text(monkeypatch):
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
            "content": "画完三个框到开口之间要不要留一拍停顿？停多久啊。",
            "latency_s": 0.5,
            "usage": {"prompt_tokens": 200, "completion_tokens": 20},
        }

    monkeypatch.setattr(vm, "chat_completion", fake_chat)
    result = asyncio.run(vc.rewrite_comment(FISH_A, settings=_settings()))
    assert result["ok"]
    assert result["text"] == "画完三个框到开口之间要不要留一拍停顿？停多久啊。"
    assert captured["thinking"] == {"type": "disabled"}
    assert captured["max_tokens"] == 140
    assert captured["messages"][0]["role"] == "system"
    assert "求指教" in captured["messages"][0]["content"]
    assert "【主脑评论草稿】" in captured["messages"][1]["content"]


def test_gate_or_rewrite_only_rewrites_flagged_drafts(monkeypatch):
    monkeypatch.setattr(vc, "_append_log", lambda record: None)
    calls = []

    async def fake_rewrite(draft, *, is_reply=False, settings=None, feedback=""):
        calls.append((draft, is_reply))
        return {
            "ok": True,
            "text": "画完三个框到开口之间要不要留一拍停顿？停多久啊。",
            "reasons": [],
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(vc, "rewrite_comment", fake_rewrite)
    settings = _settings()
    rewritten = asyncio.run(
        vc.gate_or_rewrite(
            FISH_A, is_reply=False, bvid="BV1924y127Xw", settings=settings
        )
    )
    assert rewritten["ok"] and rewritten["rewritten"]
    assert rewritten["stage"] == "rewritten"
    assert calls == [(FISH_A, False)]

    passed = asyncio.run(
        vc.gate_or_rewrite(
            BETTER, is_reply=False, bvid="BV1924y127Xw", settings=settings
        )
    )
    assert passed["ok"] and not passed["rewritten"]
    assert passed["stage"] == "draft_pass"
    assert len(calls) == 1


def test_comment_rewrite_disabled_keeps_old_behavior(monkeypatch):
    monkeypatch.setattr(vc, "_append_log", lambda record: None)
    called = []

    async def fake_rewrite(*args, **kwargs):
        called.append(True)
        return {"ok": True, "text": "should not be used"}

    monkeypatch.setattr(vc, "rewrite_comment", fake_rewrite)
    result = asyncio.run(
        vc.gate_or_rewrite(FISH_A, settings=_settings(comment_rewrite=False))
    )
    assert result["ok"]
    assert result["text"] == FISH_A
    assert result["stage"] == "disabled"
    assert called == []


def test_gate_rewrites_retry_with_feedback_after_praise_leftover(monkeypatch):
    monkeypatch.setattr(vc, "_append_log", lambda record: None)
    calls = []

    async def fake_rewrite(draft, *, is_reply=False, settings=None, feedback=""):
        calls.append(feedback)
        if len(calls) == 1:
            return {
                "ok": False,
                "text": FISH_REWRITE_LEFTOVER,
                "reasons": ["comment_praise"],
                "latency_s": 0.5,
                "usage": {},
            }
        return {
            "ok": True,
            "text": "开口前停三秒这个说法，到底怎么数啊？",
            "reasons": [],
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(vc, "rewrite_comment", fake_rewrite)
    result = asyncio.run(vc.gate_or_rewrite(FISH_C, settings=_settings()))
    assert result["ok"] and result["attempts"] == 2
    assert calls[0] == ""
    assert "夸赞" in calls[1]
