"""Tests for the proactive care fish-bag gate and its second-API rewrite."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
VOICE_DIR = ROOT / "plugins" / "astrbot_plugin_voice_fastpath"
if str(VOICE_DIR) not in sys.path:
    sys.path.insert(0, str(VOICE_DIR))

import voice_care as vc
import voice_mouth as vm

GOOD_CARE = "你那个转白班的计划，今天有没有又被夜班拖住？"
GOOD_CARE_2 = "刚才翻到一个睡觉记录，十点二十八那行还停在那儿。"
BAD_CARE = "在吗？"
BAD_CARE_2 = (
    "今天看到一个很有意思的视频，讲沟通技巧，有三个要点，首先别急，"
    "其次要听，最后再答，推荐你看看，很有启发。"
)
BAD_CARE_REWRITE_LEFTOVER = (
    "在吗？今天看到一个很有意思的视频，有三个要点，首先别急，其次要听。"
)


def _settings(*, care_rewrite: bool = True) -> dict:
    return {**vm.DEFAULT_SETTINGS, "care_rewrite": care_rewrite}


def test_care_gate_accepts_natural_openers_and_rejects_low_info_reports():
    settings = _settings()
    for good in (GOOD_CARE, GOOD_CARE_2):
        ok, reasons = vc.validate_care(good, settings)
        assert ok, (good, reasons)
    for bad in (BAD_CARE, BAD_CARE_2):
        ok, reasons = vc.validate_care(bad, settings)
        assert not ok, (bad, reasons)


def test_care_rewrite_uses_thinking_disabled_and_returns_gated_text(monkeypatch):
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
            "content": GOOD_CARE,
            "latency_s": 0.5,
            "usage": {"prompt_tokens": 200, "completion_tokens": 20},
        }

    monkeypatch.setattr(vm, "chat_completion", fake_chat)
    result = asyncio.run(vc.rewrite_care(BAD_CARE, settings=_settings()))
    assert result["ok"]
    assert result["text"] == GOOD_CARE
    assert captured["thinking"] == {"type": "disabled"}
    assert captured["max_tokens"] == 160
    assert captured["messages"][0]["role"] == "system"
    assert "在吗" in captured["messages"][0]["content"]
    assert "【主脑主动搭话草稿】" in captured["messages"][1]["content"]


def test_gate_or_rewrite_only_rewrites_flagged_care(monkeypatch):
    monkeypatch.setattr(vc, "_append_log", lambda record: None)
    calls = []

    async def fake_rewrite(draft, *, settings=None, feedback=""):
        calls.append(draft)
        return {
            "ok": True,
            "text": GOOD_CARE,
            "reasons": [],
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(vc, "rewrite_care", fake_rewrite)
    settings = _settings()
    rewritten = asyncio.run(vc.gate_or_rewrite(BAD_CARE_2, settings=settings))
    assert rewritten["ok"] and rewritten["rewritten"]
    assert rewritten["stage"] == "rewritten"
    assert rewritten["text"] == GOOD_CARE
    assert calls == [BAD_CARE_2]

    passed = asyncio.run(vc.gate_or_rewrite(GOOD_CARE, settings=settings))
    assert passed["ok"] and not passed["rewritten"]
    assert passed["stage"] == "draft_pass"
    assert len(calls) == 1


def test_care_rewrite_disabled_keeps_old_behavior(monkeypatch):
    monkeypatch.setattr(vc, "_append_log", lambda record: None)
    called = []

    async def fake_rewrite(*args, **kwargs):
        called.append(True)
        return {"ok": True, "text": "should not be used"}

    monkeypatch.setattr(vc, "rewrite_care", fake_rewrite)
    result = asyncio.run(
        vc.gate_or_rewrite(BAD_CARE, settings=_settings(care_rewrite=False))
    )
    assert result["ok"]
    assert result["text"] == BAD_CARE
    assert result["stage"] == "disabled"
    assert called == []


def test_care_gate_retries_with_feedback_after_report_leftover(monkeypatch):
    monkeypatch.setattr(vc, "_append_log", lambda record: None)
    calls = []

    async def fake_rewrite(draft, *, settings=None, feedback=""):
        calls.append(feedback)
        if len(calls) == 1:
            return {
                "ok": False,
                "text": BAD_CARE_REWRITE_LEFTOVER,
                "reasons": ["care_fish:在吗"],
                "latency_s": 0.5,
                "usage": {},
            }
        return {
            "ok": True,
            "text": GOOD_CARE,
            "reasons": [],
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(vc, "rewrite_care", fake_rewrite)
    result = asyncio.run(vc.gate_or_rewrite(BAD_CARE_2, settings=_settings()))
    assert result["ok"] and result["attempts"] == 2
    assert calls[0] == ""
    assert "低信息" in calls[1]


def test_low_info_care_is_rejected_without_rewriting(monkeypatch):
    monkeypatch.setattr(vc, "_append_log", lambda record: None)
    called = []

    async def fake_rewrite(*args, **kwargs):
        called.append(True)
        return {"ok": True, "text": "should not be used"}

    monkeypatch.setattr(vc, "rewrite_care", fake_rewrite)
    result = asyncio.run(vc.gate_or_rewrite(BAD_CARE, settings=_settings()))
    assert not result["ok"]
    assert result["stage"] == "rejected_no_content"
    assert called == []
