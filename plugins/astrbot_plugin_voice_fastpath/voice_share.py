"""Second-API style gate/rewrite for B站 shares to the owner.

`bili_share` sends a personal note to the owner through the bridge.  The main
brain still decides what to share; this module only catches report-shaped share
drafts (generic opener, praise, bullet/structured summary) and lets the mouth
rewrite them.  A concrete share is left alone.  Links are allowed here because
the share tool appends the canonical Bilibili URL.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import voice_mouth as vm

SHARE_PROMPT_PATH = vm.ROOT / "docs" / "参考" / "提示词-语音B站分享-2026-12-25.md"
SHARE_LOG_PATH = vm.ROOT / "state" / "voice_share.jsonl"

SHARE_MAX_CHARS = 500
SHARE_MAX_QUESTIONS = 2

_SHARE_BANNED = (
    "推荐大家",
    "总结一下",
    "总的来说",
    "值得一看",
    "很有启发",
    "受益匪浅",
    "分享给大家",
    "值得推荐",
    "不容错过",
    "建议你",
    "推荐你",
    "你可以试试",
    "要点",
    "几点",
    "求指教",
    "求补",
    "练习法",
)
_GENERIC_OPEN_RE = re.compile(
    r"(?:今天|刚刚|刚才|最近)?(?:看到|刷到|发现)了?一个.{0,4}"
    r"(?:很|挺|超)?(?:有意思|有趣|不错|好|精彩|值得看)的?(?:视频|短片)"
)
_NUMBERED_RE = re.compile(r"(?:第一|第二|第三)[，、,:：]")
_URL_RE = re.compile(r"https?://\S+")


def load_settings() -> dict[str, Any]:
    return vm.load_settings()


def share_prompt() -> str:
    return vm.load_prompt(SHARE_PROMPT_PATH)


def _gate_settings(settings: dict[str, Any]) -> dict[str, Any]:
    cfg = dict(settings)
    cfg["max_reply_chars"] = SHARE_MAX_CHARS
    cfg["max_questions"] = SHARE_MAX_QUESTIONS
    return cfg


def _without_urls(text: str) -> str:
    return _URL_RE.sub("", text).strip()


def validate_share(
    text: str, settings: dict[str, Any] | None = None
) -> tuple[bool, list[str]]:
    """Gate a personal B站 share; the tool appends/keeps the canonical link."""
    cfg = settings if settings is not None else load_settings()
    text = _without_urls(str(text or "").strip())
    _ok, reasons = vm.validate_reply(
        text,
        _gate_settings(cfg),
        check_memory=False,
        check_structure=False,
    )
    reasons = list(reasons)
    for phrase in _SHARE_BANNED:
        if phrase in text:
            reasons.append("share_fish:" + phrase)
    if _GENERIC_OPEN_RE.search(text):
        reasons.append("share_generic_open")
    if _NUMBERED_RE.search(text):
        reasons.append("share_numbered")
    reasons = list(dict.fromkeys(reasons))
    return (not reasons, reasons)


def _feedback_text(reasons: list[str]) -> str:
    hints: list[str] = []
    for reason in reasons:
        if reason == "too_many_questions":
            hints.append("问号超过两个")
        elif reason in {"too_long", "too_many_lines", "list_shape"}:
            hints.append("太长或像列点报告")
        elif reason in {"share_generic_open", "share_numbered"}:
            hints.append("开头太空泛或像分点总结")
        elif reason.startswith("share_fish"):
            hints.append("有夸赞、推荐套话或求指教")
        elif reason.startswith("structure:"):
            hints.append("有报告式结构词")
        elif reason.startswith("ai_phrase:"):
            hints.append("有AI客服腔")
        elif reason == "empty":
            hints.append("上一稿是空的")
        else:
            hints.append("没过门禁")
    return "、".join(dict.fromkeys(hints)) or "没过门禁"


async def rewrite_share(
    draft: str,
    *,
    bvid: str = "",
    settings: dict[str, Any] | None = None,
    feedback: str = "",
) -> dict[str, Any]:
    """Rewrite a flagged share draft through the compact mouth."""
    cfg = settings if settings is not None else load_settings()
    user_text = "【主脑分享草稿】\n" + str(draft or "").strip()
    if bvid:
        user_text += f"\n（视频 {bvid}；只保留草稿里已有的点，不要新增事实。）"
    if feedback:
        user_text += (
            f"\n上一稿被门禁拦下：{feedback}。这次只保留一个具体点，"
            "不要夸，不要从头总结，不要列点，不要自己写链接。"
        )
    result = await vm.chat_completion(
        cfg,
        [
            {"role": "system", "content": share_prompt()},
            {"role": "user", "content": user_text},
        ],
        max_tokens=240,
        temperature=0.9,
        thinking={"type": "disabled"},
    )
    text = str(result.get("content") or "").strip()
    if len(text) >= 2 and text[0] in '“"「' and text[-1] in '”"」':
        text = text[1:-1].strip()
    for prefix in ("分享：", "分享:"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
    ok, reasons = validate_share(text, cfg)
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
        SHARE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}
        with SHARE_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001, S110 - share logging must not break posting
        pass


async def gate_or_rewrite(
    draft: str,
    *,
    bvid: str = "",
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the text allowed for sharing, rewriting only flagged drafts."""
    cfg = settings if settings is not None else load_settings()
    draft = str(draft or "").strip()
    draft_ok, draft_reasons = validate_share(draft, cfg)
    base = {
        "bvid": str(bvid or ""),
        "draft": draft,
        "draft_ok": draft_ok,
        "draft_reasons": draft_reasons,
    }
    if not cfg.get("share_rewrite"):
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
            result = await rewrite_share(
                draft,
                bvid=bvid,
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
