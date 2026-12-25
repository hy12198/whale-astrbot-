"""Second-API style gate/rewrite for proactive care messages.

The relay still generates the care opener with the main brain.  This module only
gates the user-visible text before the bridge sends it: flagged report-shaped or
low-information openers ("在吗", "首先/其次/最后", three questions) are rewritten
by the compact mouth, then checked again.  A clean opener is left alone.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import voice_mouth as vm

CARE_PROMPT_PATH = vm.ROOT / "docs" / "参考" / "提示词-语音主动搭话-2026-12-25.md"
CARE_LOG_PATH = vm.ROOT / "state" / "voice_care.jsonl"

CARE_MAX_CHARS = 200
CARE_MAX_QUESTIONS = 1

_CARE_BANNED = (
    "在吗",
    "在不在",
    "首先",
    "其次",
    "总之",
    "综上",
    "总的来说",
    "总结一下",
    "推荐你",
    "建议你",
    "你可以试试",
)
_GENERIC_OPEN_RE = re.compile(
    r"(?:今天|刚刚|刚才|最近)?(?:看到|刷到|发现)了?一个.{0,6}(?:视频|短片)"
)
_LOW_INFO = {
    "在吗",
    "在不在",
    "在不在呀",
    "在吗在吗",
    "在么",
    "在嘛",
    "喂",
    "嗨",
    "哈喽",
    "你好",
    "忙吗",
}


def _is_low_info(text: str) -> bool:
    return re.sub(r"[\s\W_]+", "", str(text or "")) in _LOW_INFO


def load_settings() -> dict[str, Any]:
    return vm.load_settings()


def care_prompt() -> str:
    return vm.load_prompt(CARE_PROMPT_PATH)


def _gate_settings(settings: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(settings)
    cfg["max_reply_chars"] = CARE_MAX_CHARS
    cfg["max_questions"] = CARE_MAX_QUESTIONS
    return cfg


def validate_care(
    text: str, settings: dict[str, Any] | None = None
) -> tuple[bool, list[str]]:
    """Gate a proactive care opener before the bridge sends it."""
    cfg = settings if settings is not None else load_settings()
    text = str(text or "").strip()
    _ok, reasons = vm.validate_reply(
        text,
        _gate_settings(cfg),
        check_memory=False,
        check_structure=False,
    )
    reasons = list(reasons)
    for phrase in _CARE_BANNED:
        if phrase in text:
            reasons.append("care_fish:" + phrase)
    if _GENERIC_OPEN_RE.search(text):
        reasons.append("care_generic_open")
    reasons = list(dict.fromkeys(reasons))
    return (not reasons, reasons)


def _feedback_text(reasons: list[str]) -> str:
    hints: list[str] = []
    for reason in reasons:
        if reason == "too_many_questions":
            hints.append("问号超过一个")
        elif reason in {"too_long", "too_many_lines", "list_shape"}:
            hints.append("太长或像列点报告")
        elif reason == "care_generic_open":
            hints.append("开头太空泛")
        elif reason.startswith("care_fish"):
            hints.append("有低信息开场或套话")
        elif reason.startswith("ai_phrase:"):
            hints.append("有AI客服腔")
        elif reason == "empty":
            hints.append("上一稿是空的")
        else:
            hints.append("没过门禁")
    return "、".join(dict.fromkeys(hints)) or "没过门禁"


async def rewrite_care(
    draft: str,
    *,
    settings: dict[str, Any] | None = None,
    feedback: str = "",
) -> dict[str, Any]:
    """Rewrite a flagged care opener through the compact mouth."""
    cfg = settings if settings is not None else load_settings()
    user_text = "【主脑主动搭话草稿】\n" + str(draft or "").strip()
    if feedback:
        user_text += (
            f"\n上一稿被门禁拦下：{feedback}。这次只保留一个具体点，"
            "不要问在吗，不要解释为什么发消息，不要先夸，不要列点，不要再三连问。"
        )
    result = await vm.chat_completion(
        cfg,
        [
            {"role": "system", "content": care_prompt()},
            {"role": "user", "content": user_text},
        ],
        max_tokens=160,
        temperature=0.9,
        thinking={"type": "disabled"},
    )
    text = str(result.get("content") or "").strip()
    if len(text) >= 2 and text[0] in '“"「' and text[-1] in '”"」':
        text = text[1:-1].strip()
    for prefix in ("搭话：", "搭话:"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
    ok, reasons = validate_care(text, cfg)
    out = {key: value for key, value in result.items() if key != "content"}
    out.update({"ok": ok, "text": text, "reasons": reasons})
    return out


def _append_log(record: dict[str, Any]) -> None:
    try:
        CARE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}
        with CARE_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001, S110 - care logging must not break sending
        pass


async def gate_or_rewrite(
    draft: str,
    *,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the text allowed for sending, rewriting only flagged drafts."""
    cfg = settings if settings is not None else load_settings()
    draft = str(draft or "").strip()
    draft_ok, draft_reasons = validate_care(draft, cfg)
    base = {
        "draft": draft,
        "draft_ok": draft_ok,
        "draft_reasons": draft_reasons,
    }
    if not cfg.get("care_rewrite"):
        _append_log(
            {
                **base,
                "stage": "disabled",
                "ok": True,
                "rewritten": False,
                "text": draft,
                "final_ok": True,
                "final_reasons": [],
            }
        )
        return {
            "ok": True,
            "text": draft,
            "rewritten": False,
            "stage": "disabled",
            "reasons": draft_reasons,
            "draft_ok": draft_ok,
        }
    if _is_low_info(draft):
        reasons = list(draft_reasons) + ["care_no_content"]
        _append_log(
            {
                **base,
                "stage": "rejected_no_content",
                "ok": False,
                "rewritten": False,
                "text": "",
                "final_ok": False,
                "final_reasons": reasons,
            }
        )
        return {
            "ok": False,
            "text": "",
            "rewritten": False,
            "stage": "rejected_no_content",
            "reasons": reasons,
            "draft_ok": draft_ok,
            "latency_s": 0,
            "usage": {},
        }
    if draft_ok:
        _append_log(
            {
                **base,
                "stage": "draft_pass",
                "ok": True,
                "rewritten": False,
                "text": draft,
                "final_ok": True,
                "final_reasons": [],
            }
        )
        return {
            "ok": True,
            "text": draft,
            "rewritten": False,
            "stage": "draft_pass",
            "reasons": [],
            "draft_ok": True,
            "latency_s": 0,
            "usage": {},
        }

    attempts = 0
    first_reasons: list[str] = []
    result: dict[str, Any] = {}
    try:
        for attempt in range(2):
            feedback = "" if attempt == 0 else _feedback_text(first_reasons)
            result = await rewrite_care(draft, settings=cfg, feedback=feedback)
            attempts = attempt + 1
            if result.get("ok"):
                break
            if attempt == 0:
                first_reasons = list(result.get("reasons") or [])
    except Exception as exc:  # noqa: BLE001
        reasons = (
            list(draft_reasons)
            + list(first_reasons)
            + [f"rewrite_error:{type(exc).__name__}"]
        )
        record = {
            **base,
            "stage": "rewrite_error",
            "ok": False,
            "rewritten": False,
            "text": draft,
            "final_ok": False,
            "final_reasons": reasons,
            "attempts": attempts,
            "first_reasons": first_reasons,
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
        }
        _append_log(record)
        return {
            "ok": False,
            "text": draft,
            "rewritten": False,
            "stage": "rewrite_error",
            "reasons": reasons,
            "draft_ok": False,
            "latency_s": 0,
            "usage": {},
            "attempts": attempts,
        }

    final_text = str(result.get("text") or "").strip()
    final_ok = bool(result.get("ok"))
    record = {
        **base,
        "stage": "rewritten",
        "ok": final_ok,
        "rewritten": True,
        "text": final_text,
        "final_ok": final_ok,
        "final_reasons": result.get("reasons") or [],
        "attempts": attempts,
        "first_reasons": first_reasons,
        "latency_s": result.get("latency_s"),
        "usage": result.get("usage") or {},
    }
    _append_log(record)
    return {
        "ok": final_ok,
        "text": final_text,
        "rewritten": True,
        "stage": "rewritten",
        "reasons": result.get("reasons") or [],
        "draft_ok": False,
        "latency_s": result.get("latency_s"),
        "usage": result.get("usage") or {},
        "attempts": attempts,
    }
