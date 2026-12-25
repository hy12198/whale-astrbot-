"""Second-API style gate/rewrite for B站 comments.

The main brain still reads the video, decides the point, and calls the comment
tool.  Before the public comment is sent, this module checks for the specific
fish-bag shape the user called out ("夸一句、复述、求补一个练习法", three
questions in a row).  A clean draft is left alone; a flagged draft is rewritten
by the compact DeepSeek mouth with positive examples, then checked again.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import voice_mouth as vm

COMMENT_PROMPT_PATH = vm.ROOT / "docs" / "参考" / "提示词-语音B站评论-2026-12-25.md"
COMMENT_LOG_PATH = vm.ROOT / "state" / "voice_comment.jsonl"

COMMENT_MAX_CHARS = 160
COMMENT_MAX_QUESTIONS = 2

_COMMENT_BANNED = (
    "求指教",
    "求补",
    "练习法",
    "这句挺好",
    "挺清楚",
    "挺有用",
    "很有道理",
    "很有启发",
    "受益匪浅",
    "感谢分享",
    "谢谢分享",
    "学到了",
    "受教了",
    "干货满满",
    "醍醐灌顶",
    "值得学习",
)
_PRAISE_RE = re.compile(
    r"(?:讲得|说得|写得).{0,4}(?:很清楚|挺清楚|清楚|很好|挺好|好|有道理|对)"
    r"|(?:说法|这句|这个|那句|观点|内容|视频).{0,6}(?:挺好|不错|很好|有道理)"
)


def load_settings() -> dict[str, Any]:
    return vm.load_settings()


def comment_prompt() -> str:
    return vm.load_prompt(COMMENT_PROMPT_PATH)


def _gate_settings(settings: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(settings)
    cfg["max_reply_chars"] = COMMENT_MAX_CHARS
    cfg["max_questions"] = COMMENT_MAX_QUESTIONS
    return cfg


def validate_comment(
    text: str, settings: dict[str, Any] | None = None
) -> tuple[bool, list[str]]:
    """Gate a public B站 comment; unlike chat, it may mention the video."""
    cfg = settings if settings is not None else load_settings()
    text = str(text or "").strip()
    _ok, reasons = vm.validate_reply(
        text,
        _gate_settings(cfg),
        check_memory=False,
    )
    reasons = list(reasons)
    for phrase in _COMMENT_BANNED:
        if phrase in text:
            reasons.append("comment_fish:" + phrase)
    if _PRAISE_RE.search(text):
        reasons.append("comment_praise")
    reasons = list(dict.fromkeys(reasons))
    return (not reasons, reasons)


def _feedback_text(reasons: list[str]) -> str:
    hints: list[str] = []
    for reason in reasons:
        if reason == "too_many_questions":
            hints.append("问号超过两个")
        elif reason in {"too_long", "too_many_lines"}:
            hints.append("太长或分行太多")
        elif reason == "comment_praise" or reason.startswith("comment_fish"):
            hints.append("有夸赞、求指教或练习法套话")
        elif reason.startswith("structure:"):
            hints.append("有报告式结构词")
        elif reason.startswith("memory_claim:"):
            hints.append("有多余的声称")
        elif reason.startswith("ai_phrase:"):
            hints.append("有AI客服腔")
        elif reason == "empty":
            hints.append("上一稿是空的")
        else:
            hints.append("没过门禁")
    return "、".join(dict.fromkeys(hints)) or "没过门禁"


async def rewrite_comment(
    draft: str,
    *,
    is_reply: bool = False,
    settings: dict[str, Any] | None = None,
    feedback: str = "",
) -> dict[str, Any]:
    """Rewrite a flagged comment draft through the compact mouth."""
    cfg = settings if settings is not None else load_settings()
    user_text = "【主脑评论草稿】\n" + str(draft or "").strip()
    if is_reply:
        user_text += "\n（这是回复别人的评论；保留你回复的那个具体点。）"
    if feedback:
        user_text += (
            f"\n上一稿被门禁拦下：{feedback}。这次只保留一个具体点，"
            "不要夸，不要复述，不要求指教，不要三连问。"
        )
    result = await vm.chat_completion(
        cfg,
        [
            {"role": "system", "content": comment_prompt()},
            {"role": "user", "content": user_text},
        ],
        max_tokens=140,
        temperature=0.9,
        thinking={"type": "disabled"},
    )
    text = str(result.get("content") or "").strip()
    if len(text) >= 2 and text[0] in '“"「' and text[-1] in '”"」':
        text = text[1:-1].strip()
    for prefix in ("评论：", "评论:"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
    ok, reasons = validate_comment(text, cfg)
    out = {key: value for key, value in result.items() if key != "content"}
    out.update(
        {
            "ok": ok,
            "text": text,
            "reasons": reasons,
        }
    )
    return out


def _append_log(record: dict[str, Any]) -> None:
    try:
        COMMENT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}
        with COMMENT_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001, S110 - comment logging must not break posting
        pass


async def gate_or_rewrite(
    draft: str,
    *,
    is_reply: bool = False,
    bvid: str = "",
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the text allowed for posting, rewriting only flagged drafts."""
    cfg = settings if settings is not None else load_settings()
    draft = str(draft or "").strip()
    draft_ok, draft_reasons = validate_comment(draft, cfg)
    base = {
        "bvid": str(bvid or ""),
        "is_reply": bool(is_reply),
        "draft": draft,
        "draft_ok": draft_ok,
        "draft_reasons": draft_reasons,
    }
    if not cfg.get("comment_rewrite"):
        record = {
            **base,
            "stage": "disabled",
            "ok": True,
            "rewritten": False,
            "text": draft,
            "final_ok": True,
            "final_reasons": [],
        }
        _append_log(record)
        return {
            "ok": True,
            "text": draft,
            "rewritten": False,
            "stage": "disabled",
            "reasons": draft_reasons,
            "draft_ok": draft_ok,
        }
    if draft_ok:
        record = {
            **base,
            "stage": "draft_pass",
            "ok": True,
            "rewritten": False,
            "text": draft,
            "final_ok": True,
            "final_reasons": [],
        }
        _append_log(record)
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
            result = await rewrite_comment(
                draft,
                is_reply=is_reply,
                settings=cfg,
                feedback=feedback,
            )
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
