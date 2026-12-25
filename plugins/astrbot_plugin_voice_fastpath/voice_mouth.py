"""Compact second-API mouth for the voice fast path.

This module owns only the cheap, tool-free part of the conversation:
classification, positive examples, optional DeepSeek prefix completion, a local
gate, and read/write of the fast-path config and JSONL log.  It deliberately
does not read the full persona or memory.

The AstrBot runtime used by this project runs on ``python\\python.exe`` and has
``requests`` but not ``httpx``; HTTP therefore goes through ``requests`` in a
worker thread, never through ``httpx``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

import requests

ROOT = Path(r"D:\whale-astrbot")
CONFIG_PATH = ROOT / "state" / "voice_fastpath.json"
LOG_PATH = ROOT / "state" / "voice_fastpath.jsonl"
ASTRBOT_CONFIG = ROOT / "AstrBot" / "data" / "cmd_config.json"
PROMPT_PATH = ROOT / "docs" / "参考" / "提示词-语音快速嘴-2026-12-25.md"

DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": False,
    "comment_rewrite": False,
    "share_rewrite": False,
    "care_rewrite": False,
    "provider_source_id": "deepseek-responses",
    "api_base": "https://api.deepseek.com/beta",
    "model": "deepseek-flash",
    "prefix": True,
    "max_tokens": 140,
    "temperature": 0.9,
    "timeout_s": 10,
    "max_input_chars": 28,
    "recent_messages": 4,
    "context_chars": 120,
    "max_reply_chars": 140,
    "max_questions": 1,
    "log_path": "state/voice_fastpath.jsonl",
}


class MouthError(RuntimeError):
    """Raised when the compact mouth cannot produce a usable reply."""


_PROMPT_CACHE: dict[Path, tuple[int, str]] = {}


def load_prompt(path: str | Path) -> str:
    """Load a runtime prompt from docs, cached by mtime.

    The project convention keeps prompts under ``docs\\参考\\提示词-*`` rather
    than inside plugin directories.  If the doc is missing or empty, the caller
    fails closed and the turn/channel goes back to the main brain.
    """
    p = Path(path)
    try:
        mtime = p.stat().st_mtime_ns
        cached = _PROMPT_CACHE.get(p)
        if cached and cached[0] == mtime and cached[1]:
            return cached[1]
        text = p.read_text(encoding="utf-8").strip()
    except Exception as exc:
        raise MouthError(f"voice prompt unreadable: {p}") from exc
    if not text:
        raise MouthError(f"voice prompt empty: {p}")
    _PROMPT_CACHE[p] = (mtime, text)
    return text


def voice_prompt() -> str:
    return load_prompt(PROMPT_PATH)


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def config_path() -> Path:
    """Return the config path, allowing tests to override it with an env var."""
    raw = os.environ.get("VOICE_FASTPATH_CONFIG")
    return Path(raw) if raw else CONFIG_PATH


def load_settings(path: str | Path | None = None) -> dict[str, Any]:
    """Load settings, falling back to safe defaults on any parse problem."""
    cfg = dict(DEFAULT_SETTINGS)
    p = Path(path) if path else config_path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001 - absence/corruption means disabled
        return cfg
    if isinstance(raw, dict):
        cfg.update(raw)
    cfg["enabled"] = _as_bool(cfg.get("enabled"))
    cfg["prefix"] = _as_bool(cfg.get("prefix"))
    for key in (
        "max_tokens",
        "timeout_s",
        "max_input_chars",
        "recent_messages",
        "context_chars",
        "max_reply_chars",
        "max_questions",
    ):
        try:
            cfg[key] = int(cfg[key])
        except Exception:  # noqa: BLE001
            cfg[key] = int(DEFAULT_SETTINGS[key])
    try:
        cfg["temperature"] = float(cfg["temperature"])
    except Exception:  # noqa: BLE001
        cfg["temperature"] = float(DEFAULT_SETTINGS["temperature"])
    return cfg


def save_settings(settings: dict[str, Any], path: str | Path | None = None) -> Path:
    """Write a complete settings file (defaults first, then ``settings``)."""
    p = Path(path) if path else config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = dict(DEFAULT_SETTINGS)
    data.update(settings)
    p.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return p


def _resolve_log_path(settings: dict[str, Any]) -> Path:
    raw = str(settings.get("log_path") or "state/voice_fastpath.jsonl")
    p = Path(raw)
    return p if p.is_absolute() else ROOT / p


def append_log(settings: dict[str, Any], record: dict[str, Any]) -> None:
    """Append one JSONL decision record; never raise into the chat pipeline."""
    try:
        p = _resolve_log_path(settings)
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001, S110 - logging must never break the chat pipeline
        pass


# ---------------------------------------------------------------------------
# Voice prompt helpers


def extract_hints(system_prompt: str = "") -> dict[str, str]:
    """Pull only the short time/emotion hints out of the main system prompt."""
    text = system_prompt or ""
    hints: dict[str, str] = {}

    m = re.search(r"【时间锚点】\s*\n?(.*)", text)
    if m:
        block = m.group(1).split("\n\n", 1)[0]
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        for ln in lines:
            if ln.startswith("现在："):
                hints["now"] = ln
            elif ln.startswith("今天："):
                hints["today"] = ln
        if hints.get("now") and hints.get("today"):
            pass
    if not hints.get("now"):
        wd = "一二三四五六日"[time.localtime().tm_wday]
        hints["now"] = "现在：" + time.strftime("%H:%M") + "（本地）"
        hints["today"] = "今天：" + time.strftime("%Y-%m-%d") + " 周" + wd
    elif not hints.get("today"):
        hints["today"] = "今天：" + time.strftime("%Y-%m-%d")

    em = re.search(r"【当前情绪：[^\n】]+】", text)
    if em:
        hints["emotion"] = em.group(0)
    return hints


def build_system_prompt(system_prompt: str = "") -> str:
    """Build the compact mouth prompt with optional time/emotion context."""
    hints = extract_hints(system_prompt)
    lines: list[str] = []
    if hints.get("now"):
        lines.append(hints["now"])
    if hints.get("today"):
        lines.append(hints["today"])
    if hints.get("emotion"):
        lines.append("你此刻的情绪：" + hints["emotion"])
    parts = [voice_prompt()]
    if lines:
        parts.append("【此刻】\n" + "\n".join(lines))
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Classification: deliberately narrow.  Everything else stays on the main brain.


def _normalize(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").strip().lower()
    s = re.sub(r"\s+", "", s)
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", s)


_NICK_PREFIX = re.compile(r"^(?:小鲸鱼|小鲸|鲸鲸|鲸鱼|大肥鱼|whaley|宝宝|宝)")
_NICK_SUFFIX = re.compile(r"(?:小鲸鱼|小鲸|鲸鲸|鲸鱼|大肥鱼|whaley|宝宝|宝)$")
_LEAD_INTERJECTION = re.compile(r"^(?:哎呀|哎哟|唉+|哎+|啊+|嗯+)")


def _core(text: str) -> str:
    s = _normalize(text)
    s = _NICK_PREFIX.sub("", s, count=1)
    s = _NICK_SUFFIX.sub("", s, count=1)
    return s


_SUFFIX = r"(?:呀|啊|呢|吧|嘛|啦|哦|喔|了|宝|宝宝|哟){0,3}"

_GREET = re.compile(
    r"^(?:你)?(?:还)?(?:在吗|在不在|在么|在嘛|在否|在的|在|hello|hi|hey|嗨|哈喽|哈啰|你好|您好|早|早安|早上好|上午好|中午好|下午好|晚上好|晚安|睡了吗|睡了没|起床了吗|起了没|醒了没|醒了吗)"
    + _SUFFIX
    + r"$",
    re.IGNORECASE,
)
_SMALLTALK = re.compile(
    r"^(?:你|你在)?(?:干嘛呢|干嘛|在干嘛|干什么呢|干啥呢|忙吗|忙不忙|累不累|困不困|饿不饿|吃了吗|吃过了吗|吃饭了吗|开心吗|生气了吗|想我吗|想我没|有没有想我|最近好吗|还好吗|好不好)"
    + _SUFFIX
    + r"$",
    re.IGNORECASE,
)
_AFFECTION = re.compile(
    r"^(?:我)?(?:好|很|真|太|特别|超级)?(?:想你|想你了|好想你|特别想你|想我没|想我了吗|喜欢你|爱你|亲亲|抱抱|抱一下|摸摸|贴贴|么么|mua)"
    + _SUFFIX
    + r"$",
    re.IGNORECASE,
)
_THANKS = re.compile(
    r"^(?:谢谢|谢谢你|谢了|谢啦|感谢|多谢|辛苦|辛苦了|麻烦你了|麻烦你|受累)"
    + _SUFFIX
    + r"$",
    re.IGNORECASE,
)
_ACK = re.compile(
    r"^(?:嗯|嗯嗯|嗯呐|哦|哦哦|噢|好|好的|好吧|好嘞|好呀|好哒|行|行吧|可以|收到|知道|知道了|明白|明白了|了解|ok|okay|是的|对|对呀|对哦)"
    + r"(?:呀|啊|呢|吧|嘛|啦|了|宝|宝宝|哟){0,2}$",
    re.IGNORECASE,
)
_LAUGH = re.compile(
    r"^(?:哈{2,}|呵呵+|嘿嘿+|嘻嘻+|ha{2,}|笑死|笑死我了|好笑|乐死|绷不住了|绷不住|草{2,}|6{2,}|233+)"
    + _SUFFIX
    + r"$",
    re.IGNORECASE,
)
_EMOTION = re.compile(
    r"^(?:我|今天|现在|这会儿|我今天)?(?:好|有点|很|真|太|特别|超级)?"
    r"(?:累|困|饿|烦|难过|不开心|开心|高兴|无聊|委屈|焦虑|紧张|害怕|想哭|emo|摆烂|麻了|崩了)"
    + r"(?:了|啊|呀|死了|得要命|坏了|啦|呢|吧){0,2}$",
    re.IGNORECASE,
)

_ALLOWED: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("thanks", _THANKS),
    ("affection", _AFFECTION),
    ("laugh", _LAUGH),
    ("emotion", _EMOTION),
    ("smalltalk", _SMALLTALK),
    ("greet", _GREET),
    ("ack", _ACK),
)

# Any task/action/memory wording sends the turn back to the full brain.
_NEGATIVE = re.compile(
    r"(?:帮|搜|查|找|看|读|写|改|设置|提醒|记住|打开|关闭|运行|文件|代码|链接|视频|b站|哔哩|"
    r"表情包|图片|语音|评论|点赞|关注|分享|订单|买|卖|钱|账单|余额|任务|计划|待办|日程|"
    r"几点|几号|星期|日期|昨天|刚才|上次|那天|之前|以前|那时|当时|日记|记忆|记得|忘了|"
    r"为什么|怎么|什么|哪|谁|多少|多久|时间|发|干嘛了|干了什么|做了什么)"
)


def classify(text: str, settings: dict[str, Any] | None = None) -> str | None:
    """Return a narrow category name, or ``None`` to stay on the main brain."""
    cfg = settings or DEFAULT_SETTINGS
    core = _core(text)
    if not core:
        return None
    try:
        limit = int(cfg.get("max_input_chars", DEFAULT_SETTINGS["max_input_chars"]))
    except Exception:  # noqa: BLE001
        limit = int(DEFAULT_SETTINGS["max_input_chars"])
    if len(core) > limit:
        return None
    if _NEGATIVE.search(core):
        return None
    candidates = [core]
    # 真实微信里常带一声「唉/哎/啊/嗯」开头；只对非任务短句放宽这一声。
    stripped = _LEAD_INTERJECTION.sub("", core)
    if stripped and stripped != core:
        candidates.append(stripped)
    for candidate in candidates:
        for category, rx in _ALLOWED:
            if rx.fullmatch(candidate):
                return category
    return None


# ---------------------------------------------------------------------------
# Optional prefix opener


def _pick(options: tuple[str, ...], variant: int) -> str:
    return options[variant % len(options)]


def choose_prefix(category: str, core: str, variant: int = 0) -> str:
    """Pick a short, truthful opener for prefix continuation.

    There is no opener for an unknown category.  The defaults avoid asking a
    second question and avoid stating memories/dates.
    """
    if category == "greet":
        if "晚安" in core:
            options = ("晚安，", "晚安呀，")
        elif (
            "早安" in core
            or "早上好" in core
            or "上午好" in core
            or core in {"早", "你早"}
        ):
            options = ("早啊，", "早，", "这么早，")
        elif any(x in core for x in ("睡了吗", "睡了没")):
            options = ("还没，", "还没呢，")
        elif any(x in core for x in ("起床", "起了没", "醒了没", "醒了吗")):
            options = ("起了，", "刚醒，")
        elif "吃" in core:
            options = ("还没，", "刚吃完，")
        elif any(
            x in core
            for x in ("在吗", "在不在", "在么", "在嘛", "在否", "在的", "在", "你还在")
        ):
            options = ("在，", "在呢，", "嗯，")
        elif any(
            x in core
            for x in ("嗨", "哈喽", "哈啰", "你好", "您好", "hello", "hi", "hey")
        ):
            options = ("嗨，", "在呢，", "嗯，")
        else:
            options = ("嗯，", "在，")
    elif category == "smalltalk":
        if "干嘛" in core or "干什么" in core or "干啥" in core:
            options = ("没干嘛，", "发呆呢，")
        elif "忙" in core:
            options = ("还行，", "有点忙，")
        elif any(x in core for x in ("累不累", "困不困", "饿不饿")):
            options = ("有点，", "还好，")
        elif "吃" in core:
            options = ("还没，", "刚吃完，")
        elif any(x in core for x in ("想我吗", "想我没", "有没有想我")):
            options = ("想了，", "嗯，")
        elif "开心吗" in core:
            options = ("还行，", "挺开心的，")
        elif "生气" in core:
            options = ("没有，", "没生气，")
        elif any(x in core for x in ("最近好吗", "还好吗", "好不好")):
            options = ("还行，", "挺好的，")
        else:
            options = ("嗯，", "还行，")
    elif category == "thanks":
        options = ("客气什么，", "嗯，", "谢什么，")
    elif category == "affection":
        options = ("嗯，", "……嗯，", "知道了，", "啧，")
    elif category == "ack":
        options = ("嗯，", "行，", "好，", "嗯。", "行。")
    elif category == "laugh":
        options = ("笑什么，", "哈哈，", "乐成这样，", "怎么了，")
    elif category == "emotion":
        options = ("嗯，", "唔，", "怎么了，", "先别硬撑，")
    else:
        return ""
    return _pick(options, variant)


# ---------------------------------------------------------------------------
# Recent context (text only)

_STICKER_TAG = re.compile(r"\[\[sticker:[^\]]+\]\]")


def _part_text(part: Any) -> str:
    if isinstance(part, str):
        return part
    if isinstance(part, dict):
        return str(part.get("text") or "")
    return str(getattr(part, "text", "") or "")


def _message_text(msg: Any) -> str:
    content = (
        msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", "")
    )
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "".join(_part_text(part) for part in content)
    else:
        text = ""
    return _STICKER_TAG.sub("", text).strip()


def recent_messages(
    contexts: Any,
    *,
    limit: int = 4,
    max_chars: int = 120,
    current_text: str = "",
) -> list[dict[str, str]]:
    """Return the last few plain user/assistant messages, newest included last."""
    out: list[tuple[str, str]] = []
    for msg in reversed(list(contexts or [])):
        if len(out) >= limit:
            break
        role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", "")
        if role not in ("user", "assistant"):
            continue
        if role == "assistant":
            tool_calls = (
                msg.get("tool_calls")
                if isinstance(msg, dict)
                else getattr(msg, "tool_calls", None)
            )
            if tool_calls:
                continue
        text = _message_text(msg)
        if not text:
            continue
        # Skip injected hint blocks that sometimes travel as a user message.
        if text.startswith("【") and len(text) > 30:
            continue
        if len(text) > max_chars:
            text = text[:max_chars] + "…"
        out.append((role, text))
    out.reverse()
    if (
        out
        and out[-1][0] == "user"
        and _normalize(out[-1][1]) == _normalize(current_text)
    ):
        out.pop()
    return [{"role": role, "content": text} for role, text in out]


_TASK_CONTEXT_MARKERS = (
    "要我",
    "要不要",
    "确认",
    "同意",
    "帮你",
    "我来",
    "交给我",
    "待确认",
    "稍等",
    "马上",
    "设置",
    "提醒",
    "安排",
    "发送",
    "打开",
    "关闭",
    "文件",
    "代码",
    "任务",
    "执行",
    "运行",
    "查一下",
    "搜一下",
    "去查",
    "来查",
    "去做",
    "来改",
    "改好",
)


def _last_assistant_text(history: Any) -> str:
    for msg in reversed(list(history or [])):
        role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", "")
        if role != "assistant":
            continue
        tool_calls = (
            msg.get("tool_calls")
            if isinstance(msg, dict)
            else getattr(msg, "tool_calls", None)
        )
        if tool_calls:
            continue
        text = _message_text(msg)
        if text:
            return text
    return ""


def context_needs_main(history: Any, category: str) -> bool:
    """Keep a confirmation such as '好' on main when a task may be pending.

    The mouth has no tools.  If the previous assistant turn asked whether to do
    something (or left a task open), an acknowledgement must reach the full
    brain so a confirmation is not lost.  Ordinary '好' after '晚安' or '路上
    小心' remains eligible.
    """
    last = _last_assistant_text(history)
    if not last:
        return False
    has_question = (
        "？" in last or "?" in last or last.rstrip().endswith(("吗", "么", "呢"))
    )
    has_task = any(marker in last for marker in _TASK_CONTEXT_MARKERS)
    if category == "ack" and (has_question or has_task or len(last) > 160):
        return True
    # If the previous turn was a task question, even a tone switch should let
    # the full brain see the pending context.
    return bool(has_question and has_task)


# ---------------------------------------------------------------------------
# HTTP call


def _provider_key(settings: dict[str, Any]) -> str:
    try:
        cfg = json.loads(ASTRBOT_CONFIG.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise MouthError(f"cannot read provider config: {type(exc).__name__}") from exc
    source_id = str(settings.get("provider_source_id") or "")
    for src in cfg.get("provider_sources") or []:
        if isinstance(src, dict) and src.get("id") == source_id:
            key = src.get("key")
            if isinstance(key, list):
                for item in key:
                    if str(item or "").strip():
                        return str(item).strip()
            elif str(key or "").strip():
                return str(key).strip()
            raise MouthError(f"provider source has no key: {source_id}")
    raise MouthError(f"provider source not found: {source_id}")


def _endpoint(base: str) -> str:
    base = str(base or "").rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _post_chat(
    url: str, key: str, payload: dict[str, Any], timeout_s: float
) -> tuple[int, dict[str, Any]]:
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=(min(3.0, timeout_s), timeout_s),
        )
    except Exception as exc:
        raise MouthError(f"http_error: {type(exc).__name__}") from exc
    try:
        data = resp.json()
    except Exception as exc:
        raise MouthError(f"non_json_response: HTTP {resp.status_code}") from exc
    if resp.status_code != 200:
        detail = str(data)[:400]
        raise MouthError(f"HTTP {resp.status_code}: {detail}")
    if not isinstance(data, dict):
        raise MouthError("response is not a JSON object")
    return resp.status_code, data


def _usage_summary(usage: Any) -> dict[str, Any]:
    if not isinstance(usage, dict):
        return {}
    details = usage.get("completion_tokens_details") or {}
    prompt_details = usage.get("prompt_tokens_details") or {}
    out: dict[str, Any] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if key in usage:
            out[key] = usage[key]
    if isinstance(details, dict) and "reasoning_tokens" in details:
        out["reasoning_tokens"] = details["reasoning_tokens"]
    if isinstance(prompt_details, dict) and "cached_tokens" in prompt_details:
        out["cached_tokens"] = prompt_details["cached_tokens"]
    return out


async def chat_completion(
    settings: dict[str, Any],
    messages: list[dict[str, Any]],
    *,
    max_tokens: int | None = None,
    temperature: float | None = None,
    thinking: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send a tool-free Chat Completions request and return raw text/evidence."""
    key = _provider_key(settings)
    model = str(settings.get("model") or DEFAULT_SETTINGS["model"])
    api_base = str(settings.get("api_base") or DEFAULT_SETTINGS["api_base"])
    timeout_s = float(settings.get("timeout_s") or DEFAULT_SETTINGS["timeout_s"])
    if timeout_s <= 0:
        timeout_s = float(DEFAULT_SETTINGS["timeout_s"])
    if max_tokens is None:
        max_tokens = int(settings.get("max_tokens") or DEFAULT_SETTINGS["max_tokens"])
    if temperature is None:
        temperature = float(
            settings.get("temperature") or DEFAULT_SETTINGS["temperature"]
        )

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "stream": False,
    }
    if thinking is not None:
        payload["thinking"] = thinking
    url = _endpoint(api_base)
    started = time.perf_counter()
    _status, data = await asyncio.to_thread(_post_chat, url, key, payload, timeout_s)
    latency_s = time.perf_counter() - started

    choices = data.get("choices") or []
    if not isinstance(choices, list) or not choices:
        raise MouthError("response has no choices")
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(_part_text(part) for part in content)

    return {
        "ok": True,
        "content": str(content or "").strip(),
        "latency_s": round(latency_s, 3),
        "usage": _usage_summary(data.get("usage")),
        "model": model,
        "provider_source_id": str(settings.get("provider_source_id") or ""),
        "api_base": api_base,
        "finish_reason": first.get("finish_reason"),
    }


async def complete(
    settings: dict[str, Any],
    text: str,
    contexts: Any = None,
    *,
    category: str | None = None,
    system_prompt: str = "",
    variant: int | None = None,
) -> dict[str, Any]:
    """Call the compact chat mouth and return text plus evidence."""
    category = category or ""
    core = _core(text)
    variant = int(time.time()) if variant is None else int(variant)
    prefix = ""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt(system_prompt)},
    ]
    messages.extend(
        recent_messages(
            contexts,
            limit=int(
                settings.get("recent_messages") or DEFAULT_SETTINGS["recent_messages"]
            ),
            max_chars=int(
                settings.get("context_chars") or DEFAULT_SETTINGS["context_chars"]
            ),
            current_text=text,
        )
    )
    messages.append({"role": "user", "content": text})
    if settings.get("prefix"):
        prefix = choose_prefix(category, core, variant=variant)
        if prefix:
            messages.append({"role": "assistant", "content": prefix, "prefix": True})

    result = await chat_completion(settings, messages)
    continuation = result["content"]
    if prefix and continuation.startswith(prefix):
        continuation = continuation[len(prefix) :].lstrip()
    full = (prefix + continuation).strip() if prefix else continuation
    if not full:
        raise MouthError("empty completion")

    result.update(
        {
            "ok": True,
            "text": full,
            "continuation": continuation,
            "category": category,
            "prefix": prefix,
        }
    )
    return result


# ---------------------------------------------------------------------------
# Local gate


_AI_PHRASES = (
    "作为人工智能",
    "作为一个AI",
    "作为一个AI助手",
    "语言模型",
    "客服",
    "助手",
    "我这边",
    "刷首页",
    "希望对你",
    "如果你需要",
    "有什么可以帮",
)
_STRUCTURE_PHRASES = (
    "首先",
    "其次",
    "最后",
    "总之",
    "综上",
    "值得一提的是",
    "不得不说",
    "以下几点",
    "总结如下",
    "以下是",
    "建议你",
    "你可以试试",
    "推荐你",
)
# The fast mouth must not invent having watched/read/fixed something; those
# turns belong to the full brain and its tools.
_MEMORY_PHRASES = (
    "视频",
    "B站",
    "b站",
    "看过",
    "看了",
    "读了",
    "刷了",
    "记得",
    "上次",
    "昨天",
    "那天",
    "刚才",
    "我想起了",
    "我帮你",
    "帮你改",
    "处理好了",
    "改好了",
)


def validate_reply(
    text: str,
    settings: dict[str, Any] | None = None,
    *,
    check_memory: bool = True,
    check_structure: bool = True,
) -> tuple[bool, list[str]]:
    """Reject report-shaped or memory-shaped output before it reaches the user."""
    cfg = settings or DEFAULT_SETTINGS
    text = str(text or "").strip()
    reasons: list[str] = []
    if not text:
        reasons.append("empty")
    try:
        max_chars = int(cfg.get("max_reply_chars", DEFAULT_SETTINGS["max_reply_chars"]))
    except Exception:  # noqa: BLE001
        max_chars = int(DEFAULT_SETTINGS["max_reply_chars"])
    if len(text) > max_chars:
        reasons.append("too_long")
    if text.count("\n") > 2:
        reasons.append("too_many_lines")
    try:
        max_questions = int(cfg.get("max_questions", DEFAULT_SETTINGS["max_questions"]))
    except Exception:  # noqa: BLE001
        max_questions = int(DEFAULT_SETTINGS["max_questions"])
    if text.count("？") + text.count("?") > max_questions:
        reasons.append("too_many_questions")
    if re.search(r"(?m)^\s*(?:[-*•]|\d+[.、)])\s*", text):
        reasons.append("list_shape")
    if text.startswith("#") or "```" in text or "`" in text:
        reasons.append("markdown")
    if "[[" in text or "]]" in text:
        reasons.append("bracket_marker")
    if re.search(r"https?://", text):
        reasons.append("link")
    for phrase in _AI_PHRASES:
        if phrase in text:
            reasons.append("ai_phrase:" + phrase)
    if check_structure:
        for phrase in _STRUCTURE_PHRASES:
            if phrase in text:
                reasons.append("structure:" + phrase)
    if check_memory:
        for phrase in _MEMORY_PHRASES:
            if phrase in text:
                reasons.append("memory_claim:" + phrase)
    for phrase, limit in (
        ("无语", 1),
        ("还是", 2),
        ("不是", 2),
        ("就是", 3),
        ("那种", 1),
        ("这个", 2),
        ("那个", 2),
    ):
        if text.count(phrase) > limit:
            reasons.append("repeat:" + phrase)
    return (not reasons, reasons)
