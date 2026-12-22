"""她自己的闹钟（T-1）。

存储：plugins/astrbot_plugin_whale_alive/data/wake.json
边界全部写死在调度器里，她改不了：
  - 最早 30 分钟后（设 10 分钟 → 自动改成 30，并告知她）；
  - 最长 12 小时（设「一周后」→ 截断为 12 小时）；
  - 最多 +6 次/天（总深醒 ≤7）；
  - 她说「不想醒」：系统不再自动/兜底/保底叫醒，主动搭话也会停；主人消息或她自己定的闹钟仍会醒；
  - 主人消息永远即时叫醒（这部分在 AstrBot 对话链路里，不经过这里）。
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

DATA_DIR = Path(__file__).parent / "data"
WAKE_FILE = DATA_DIR / "wake.json"

MIN_DELAY_MIN = 30        # 最早 30 分钟后
MAX_DELAY_HOURS = 12      # 最长 12 小时
MAX_ALARMS_PER_DAY = 6    # 她自己加的深醒上限（2026-12-18 主人上调 3→6）
MIN_DEEP_GAP_MIN = 30     # 两次深醒之间至少 30 分钟
FALLBACK_HOURS = 12       # 最长睡眠兜底

# C-14（2026-12-19 主人拍板）：作息默认值交给她改，硬边界留在代码里。
# 可改：窗口、系统间隔、每天系统叫醒次数、兜底小时数、今天额外几次；
# 不可改（不在 rhythm 里）：总深醒 ≤7、两次深醒 ≥30 分钟、主人消息必醒、
# 自定闹钟规则、rest 静默。改作息不解除 rest，也不动已排队的闹钟。
RHYTHM_WINDOW_EARLIEST = 7 * 60          # 窗口最早上限 07:00
RHYTHM_WINDOW_LATEST = 23 * 60 + 30      # 窗口最晚上限 23:30
RHYTHM_MIN_WINDOW_MIN = 6 * 60           # 窗口至少 6 小时
RHYTHM_GAP_HOURS = (1.0, 6.0)            # 两次系统叫醒间隔
RHYTHM_MAX_PER_DAY = (1, 6)              # 每天系统叫醒次数
RHYTHM_FALLBACK_HOURS = (6.0, 24.0)      # 最长不醒兜底
RHYTHM_MAX_EXTRA_TODAY = 3               # 今天额外最多多醒几次
HARD_TOTAL_DEEP_WAKES = 7                # 和 main.MAX_DEEP_WAKES_PER_DAY 一致（有测试守着）
DEFAULT_RHYTHM = {
    "activeFrom": "09:00",
    "activeTo": "22:30",
    "gapHours": 3.0,
    "maxPerDay": 3,
    "fallbackHours": 12.0,
}

_REST_WORDS = ("不想醒", "不想被叫醒", "别叫我", "别叫醒", "不要叫醒", "先不醒")
_WISH_RE = re.compile(
    r"^\s*我想\s*(?:在|到)?\s*(.+?)\s*(?:再)?醒(?:来)?\s*[吧啊]?\s*[。.!！]?\s*$"
)


def _now_ms(now_ms: int | None) -> int:
    return int(time.time() * 1000) if now_ms is None else int(now_ms)


def _day(ms: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ms / 1000))


def _hhmm(ms: int) -> str:
    return time.strftime("%H:%M", time.localtime(ms / 1000))


def load() -> dict:
    try:
        data = json.loads(WAKE_FILE.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save(data: dict) -> None:
    WAKE_FILE.parent.mkdir(parents=True, exist_ok=True)
    WAKE_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _tomorrow_at(now_ms: int, hh: int, mm: int = 0) -> int:
    dt = datetime.fromtimestamp(now_ms / 1000) + timedelta(days=1)
    dt = dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return int(dt.timestamp() * 1000)


def _today_at(now_ms: int, hh: int, mm: int = 0) -> int:
    dt = datetime.fromtimestamp(now_ms / 1000).replace(
        hour=hh, minute=mm, second=0, microsecond=0
    )
    return int(dt.timestamp() * 1000)


def _next_clock(now_ms: int, hh: int, mm: int = 0) -> int:
    target = _today_at(now_ms, hh, mm)
    if target <= now_ms:
        target = _tomorrow_at(now_ms, hh, mm)
    return target


def parse_when(when: str, now_ms: int | None = None) -> tuple[str, int | None]:
    """解析她说的时间：返回 ("rest", None) 或 ("at", 时间戳)。

    支持：「不想醒」「2 小时后」「20 分钟」「20:30」「20点30」「20点半」
    「明天早上」「今晚」「明天 08:00」「明早8点」「N 天后」「一周后」。
    """
    now = _now_ms(now_ms)
    s = " ".join(str(when or "").split())
    if not s:
        raise ValueError("没说什么时候")
    if any(w in s for w in _REST_WORDS):
        return "rest", None

    if "半小时后" in s or "半个小时后" in s:
        return "at", now + 30 * 60 * 1000
    m = re.search(r"(\d+)\s*分钟(?:后|之后)?", s)
    if m:
        return "at", now + int(m.group(1)) * 60 * 1000
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:个)?小时(?:后|之后)?", s)
    if m:
        return "at", now + int(float(m.group(1)) * 60 * 60 * 1000)

    if "明天早上" in s or "明天上午" in s or s in ("明天", "明早"):
        return "at", _tomorrow_at(now, 9, 0)

    m = re.search(r"(\d+)\s*天(?:后|之后)?", s)
    if m:
        return "at", now + int(m.group(1)) * 86_400 * 1000
    if re.search(r"(?:一|1)\s*(?:周|星期)(?:后|之后)", s):
        return "at", now + 7 * 86_400 * 1000
    m = re.search(r"(\d+)\s*(?:周|星期)(?:后|之后)", s)
    if m:
        return "at", now + int(m.group(1)) * 7 * 86_400 * 1000

    # 具体钟点：20:30 / 20点30 / 20点半 / 20点；也认「明天 08:00」「明早8点」「今晚8:30」
    m = re.fullmatch(
        r"(今天|今晚|今夜|明天|明早|明日|后天|大后天)?\s*"
        r"(凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*"
        r"(\d{1,2})\s*[:：点]\s*(半|\d{1,2})?\s*",
        s,
    )
    if m:
        day_word, prefix, hh_s, mm_part = m.groups()
        hh = int(hh_s)
        mm_part = mm_part or ""
        mm = 30 if mm_part == "半" else int(mm_part or 0)
        prefix = prefix or ""
        if day_word in ("今晚", "今夜"):
            prefix = prefix or "晚上"
        elif day_word == "明早":
            prefix = prefix or "早上"
        if prefix in ("下午", "傍晚", "晚上", "今晚") and hh < 12:
            hh += 12
        elif prefix == "中午" and hh < 11:
            hh += 12
        elif prefix == "凌晨" and hh == 12:
            hh = 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            if day_word:
                days = {
                    "今天": 0,
                    "今晚": 0,
                    "今夜": 0,
                    "明天": 1,
                    "明早": 1,
                    "明日": 1,
                    "后天": 2,
                    "大后天": 3,
                }[day_word]
                base = datetime.fromtimestamp(now / 1000).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                target = base + timedelta(days=days, hours=hh, minutes=mm)
                return "at", int(target.timestamp() * 1000)
            return "at", _next_clock(now, hh, mm)

    if s in ("今晚", "晚上"):
        return "at", _next_clock(now, 20, 0)
    if s in ("早上", "上午"):
        return "at", _next_clock(now, 9, 0)
    if s == "中午":
        return "at", _next_clock(now, 12, 0)
    if s == "下午":
        return "at", _next_clock(now, 15, 0)

    raise ValueError(f"看不懂「{s}」；可以写：2 小时后 / 20:30 / 明天 08:00 / 明天早上")


def _pending_of(data: dict) -> list[dict]:
    """所有还没触发的闹钟，按时间排序（兼容只有顶层 at 的旧数据）。"""
    out: list[dict] = []
    raw = data.get("pending")
    if isinstance(raw, list):
        for x in raw:
            if isinstance(x, dict) and int(x.get("at") or 0) > 0:
                out.append(
                    {
                        "at": int(x["at"]),
                        "why": str(x.get("why") or ""),
                        "madeAt": int(x.get("madeAt") or 0),
                    }
                )
    top = int(data.get("at") or 0)
    if top and not any(int(x["at"]) == top for x in out):
        out.append(
            {
                "at": top,
                "why": str(data.get("why") or ""),
                "madeAt": int(data.get("madeAt") or 0),
            }
        )
    out.sort(key=lambda x: x["at"])
    return out


def _parse_hhmm(value) -> int | None:
    """「07:00」/「7:00」/「7点30」/「7点半」→ 当天分钟数；看不懂返回 None。"""
    text = str(value if value is not None else "").strip()
    m = re.fullmatch(r"(\d{1,2})\s*[:：点]\s*(半|\d{1,2})?\s*", text)
    if not m:
        return None
    hh = int(m.group(1))
    part = m.group(2) or "0"
    mm = 30 if part == "半" else int(part)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    return hh * 60 + mm


def _fmt_hhmm(minutes: int) -> str:
    return f"{int(minutes) // 60:02d}:{int(minutes) % 60:02d}"


def _number(value) -> float | None:
    try:
        return float(str(value).strip())
    except Exception:  # noqa: BLE001
        return None


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _hours_text(value: float) -> str:
    return f"{float(value):g} 小时"


def rhythm_of(data: dict | None = None) -> dict:
    """读她的作息（默认 09:00–22:30 / 3h / 3 次 / 12h）；没有或坏了退回默认。"""
    raw = (data or {}).get("rhythm")
    raw = raw if isinstance(raw, dict) else {}
    from_min = _parse_hhmm(raw.get("activeFrom"))
    to_min = _parse_hhmm(raw.get("activeTo"))
    if from_min is None:
        from_min = _parse_hhmm(DEFAULT_RHYTHM["activeFrom"])
    if to_min is None:
        to_min = _parse_hhmm(DEFAULT_RHYTHM["activeTo"])
    from_min = max(from_min, RHYTHM_WINDOW_EARLIEST)
    to_min = min(to_min, RHYTHM_WINDOW_LATEST)
    if from_min >= to_min:  # 坏了 → 整体退回默认
        from_min = _parse_hhmm(DEFAULT_RHYTHM["activeFrom"])
        to_min = _parse_hhmm(DEFAULT_RHYTHM["activeTo"])
    gap = _number(raw.get("gapHours", DEFAULT_RHYTHM["gapHours"]))
    if gap is None:
        gap = DEFAULT_RHYTHM["gapHours"]
    per_day = _number(raw.get("maxPerDay", DEFAULT_RHYTHM["maxPerDay"]))
    if per_day is None:
        per_day = DEFAULT_RHYTHM["maxPerDay"]
    fallback = _number(raw.get("fallbackHours", DEFAULT_RHYTHM["fallbackHours"]))
    if fallback is None:
        fallback = DEFAULT_RHYTHM["fallbackHours"]
    return {
        "activeFrom": _fmt_hhmm(from_min),
        "activeTo": _fmt_hhmm(to_min),
        "activeFromMin": from_min,
        "activeToMin": to_min,
        "gapHours": _clamp(gap, *RHYTHM_GAP_HOURS),
        "maxPerDay": int(_clamp(int(round(per_day)), *RHYTHM_MAX_PER_DAY)),
        "fallbackHours": _clamp(fallback, *RHYTHM_FALLBACK_HOURS),
        "updatedAt": int(raw.get("updatedAt") or 0),
        "why": str(raw.get("why") or ""),
    }


def today_extra(data: dict | None = None, day: str | None = None) -> int:
    """今天额外多给几次（只认当天，过期自动失效）。"""
    raw = (data or {}).get("rhythm")
    today = raw.get("today") if isinstance(raw, dict) else None
    if not isinstance(today, dict):
        return 0
    if day is None:
        day = _day(_now_ms(None))
    if str(today.get("day") or "") != str(day):
        return 0
    value = _number(today.get("extra"))
    if value is None or value <= 0:
        return 0
    return int(min(RHYTHM_MAX_EXTRA_TODAY, value))


def rhythm_summary(data: dict | None = None, now_ms: int | None = None) -> str:
    """给她看的一行「你现在的作息」。深醒 prompt 与对话 prompt 共用。"""
    if data is None:
        data = load()
    r = rhythm_of(data)
    extra = today_extra(data, _day(_now_ms(now_ms)))
    text = (
        "你现在的作息："
        f"系统醒着窗口 {r['activeFrom']}–{r['activeTo']}，"
        f"两次系统叫醒至少隔 {_hours_text(r['gapHours'])}，"
        f"每天系统叫醒最多 {r['maxPerDay']} 次，"
        f"最长 {_hours_text(r['fallbackHours'])} 没醒就兜底叫一次"
    )
    if extra:
        text += f"；今天额外多给 {extra} 次（今天系统叫醒最多 {r['maxPerDay'] + extra} 次）"
    text += (
        f"。总深醒每天最多 {HARD_TOTAL_DEEP_WAKES} 次、"
        f"两次深醒至少隔 {MIN_DEEP_GAP_MIN} 分钟、主人消息随时叫醒。"
    )
    if r["updatedAt"]:
        text += (
            "（"
            + time.strftime("%m-%d %H:%M", time.localtime(r["updatedAt"] / 1000))
            + " 改过"
        )
        if r["why"]:
            text += "；理由：" + r["why"]
        text += "）"
    else:
        text += "（默认）"
    return text


def set_rhythm(
    active_from=None,
    active_to=None,
    gap_hours=None,
    max_per_day=None,
    fallback_hours=None,
    extra_today=None,
    why: str = "",
    now_ms: int | None = None,
) -> dict:
    """改她的作息（C-14）。只写 wake.json 的 rhythm；硬边界不在这里。

    - 窗口 07:00–23:30 封顶、至少 6 小时；起点 ≥ 终点直接拒绝；
    - gap_hours 1–6；max_per_day 1–6；fallback_hours 6–24；
    - extra_today 1–3（只影响今天），0 取消今天的额外；
    - 改作息不解除 rest，也不动已排队的闹钟。
    """
    now = _now_ms(now_ms)
    day = _day(now)
    data = load()
    current = rhythm_of(data)
    from_min = current["activeFromMin"]
    to_min = current["activeToMin"]
    notes: list[str] = []
    changes: dict = {}

    from_text = str(active_from).strip() if active_from not in (None, "") else ""
    to_text = str(active_to).strip() if active_to not in (None, "") else ""
    if from_text:
        parsed = _parse_hhmm(from_text)
        if parsed is None:
            return {
                "ok": False,
                "kind": "invalid",
                "note": f"看不懂窗口起点「{from_text}」，用 HH:MM（例如 07:00）。",
            }
        from_min = parsed
    if to_text:
        parsed = _parse_hhmm(to_text)
        if parsed is None:
            return {
                "ok": False,
                "kind": "invalid",
                "note": f"看不懂窗口终点「{to_text}」，用 HH:MM（例如 23:30）。",
            }
        to_min = parsed
    if from_text or to_text:
        if from_min < RHYTHM_WINDOW_EARLIEST:
            from_min = RHYTHM_WINDOW_EARLIEST
            notes.append("窗口最早 07:00")
        if to_min > RHYTHM_WINDOW_LATEST:
            to_min = RHYTHM_WINDOW_LATEST
            notes.append("窗口最晚 23:30")
        if from_min >= to_min:
            return {
                "ok": False,
                "kind": "invalid",
                "note": f"窗口起点（{_fmt_hhmm(from_min)}）要早于终点（{_fmt_hhmm(to_min)}）。",
            }
        if to_min - from_min < RHYTHM_MIN_WINDOW_MIN:
            if from_min + RHYTHM_MIN_WINDOW_MIN <= RHYTHM_WINDOW_LATEST:
                to_min = from_min + RHYTHM_MIN_WINDOW_MIN
            else:
                from_min = to_min - RHYTHM_MIN_WINDOW_MIN
            notes.append("窗口至少 6 小时")
        changes["activeFrom"] = _fmt_hhmm(from_min)
        changes["activeTo"] = _fmt_hhmm(to_min)

    if gap_hours not in (None, ""):
        value = _number(gap_hours)
        if value is None:
            return {
                "ok": False,
                "kind": "invalid",
                "note": f"看不懂间隔「{gap_hours}」，给 1–6 的小时数。",
            }
        clamped = _clamp(value, *RHYTHM_GAP_HOURS)
        if clamped != value:
            notes.append("间隔只能 1–6 小时")
        changes["gapHours"] = clamped
    if max_per_day not in (None, ""):
        value = _number(max_per_day)
        if value is None:
            return {
                "ok": False,
                "kind": "invalid",
                "note": f"看不懂「{max_per_day}」，每天系统叫醒给 1–6 的整数。",
            }
        count = int(round(value))
        clamped_n = int(_clamp(count, *RHYTHM_MAX_PER_DAY))
        if clamped_n != count:
            notes.append("每天系统叫醒只能 1–6 次")
        changes["maxPerDay"] = clamped_n
    if fallback_hours not in (None, ""):
        value = _number(fallback_hours)
        if value is None:
            return {
                "ok": False,
                "kind": "invalid",
                "note": f"看不懂兜底「{fallback_hours}」，给 6–24 的小时数。",
            }
        clamped = _clamp(value, *RHYTHM_FALLBACK_HOURS)
        if clamped != value:
            notes.append("兜底只能 6–24 小时")
        changes["fallbackHours"] = clamped
    extra = None
    if extra_today not in (None, ""):
        value = _number(extra_today)
        if value is None:
            return {
                "ok": False,
                "kind": "invalid",
                "note": f"看不懂今天额外几次「{extra_today}」，给 0–3。",
            }
        if value <= 0:
            extra = 0
        else:
            amount = int(min(RHYTHM_MAX_EXTRA_TODAY, value))
            if amount != int(value):
                notes.append("今天最多额外 3 次")
            extra = amount
        changes["extraToday"] = extra

    if not changes:
        return {
            "ok": False,
            "kind": "empty",
            "note": "没说改什么：可以改窗口（active_from/active_to）、间隔（gap_hours）、"
            "每天系统叫醒次数（max_per_day）、兜底（fallback_hours），或今天多醒几次（extra_today）。",
        }

    rhythm = data.get("rhythm")
    rhythm = dict(rhythm) if isinstance(rhythm, dict) else {}
    rhythm.update(
        {
            "activeFrom": _fmt_hhmm(from_min),
            "activeTo": _fmt_hhmm(to_min),
            "gapHours": float(changes.get("gapHours", current["gapHours"])),
            "maxPerDay": int(changes.get("maxPerDay", current["maxPerDay"])),
            "fallbackHours": float(
                changes.get("fallbackHours", current["fallbackHours"])
            ),
            "updatedAt": now,
            "madeBy": "her",
            "why": str(why or "")[:200],
        }
    )
    if extra is not None:
        if extra <= 0:
            rhythm.pop("today", None)
        else:
            rhythm["today"] = {
                "day": day,
                "extra": extra,
                "madeAt": now,
                "why": str(why or "")[:200],
            }
    items = list(data.get("items") or [])
    items.append(
        {
            "madeAt": now,
            "day": day,
            "madeBy": "her",
            "kind": "rhythm",
            "why": str(why or "")[:200],
            "changes": changes,
            "clamped": notes,
        }
    )
    data["items"] = items[-50:]
    data["rhythm"] = rhythm
    save(data)
    note = "好，作息记下了。" + rhythm_summary(data, now)
    if notes:
        note += "（" + "，".join(notes) + "）"
    return {"ok": True, "kind": "rhythm", "note": note, "rhythm": rhythm}


def set_wake(
    when: str, why: str = "", now_ms: int | None = None
) -> dict:
    """设一个自己的闹钟，或记录「不想醒」。边界在这里强制执行。"""
    now = _now_ms(now_ms)
    kind, target = parse_when(when, now)
    day = _day(now)
    data = load()
    items = list(data.get("items") or [])
    reason = str(why or "")[:200]

    if kind == "rest":
        # rest 只静默系统侧（节奏/兜底/保底）；她自己已经定好的闹钟仍要响，
        # 所以 at / why / pending 一律保留，不能顺手清空。
        data.update(
            {
                "at": int(data.get("at") or 0),
                "madeBy": "her",
                "rest": True,
                "restSince": now,
            }
        )
        items.append(
            {
                "madeAt": now,
                "day": day,
                "madeBy": "her",
                "kind": "rest",
                "why": reason,
            }
        )
        data["items"] = items[-50:]
        save(data)
        return {
            "ok": True,
            "kind": "rest",
            "note": "记下了，不想醒。系统不会再自动叫醒你，也不会主动搭话（没有 3 小时节奏、12 小时兜底或 9 点保底）；"
            "你说话或自己定闹钟时会醒。想醒的时候再跟我说个时间就行。",
        }

    used_today = sum(
        1 for it in items if it.get("kind") == "alarm" and it.get("day") == day
    )
    if used_today >= MAX_ALARMS_PER_DAY:
        return {
            "ok": False,
            "kind": "limit",
            "note": f"今天你已经给自己定过 {MAX_ALARMS_PER_DAY} 次醒了"
            f"（一天最多加 {MAX_ALARMS_PER_DAY} 次），这次定不了。",
        }

    min_at = now + MIN_DELAY_MIN * 60 * 1000
    max_at = now + MAX_DELAY_HOURS * 3600 * 1000
    at = int(target or 0)
    notes: list[str] = []
    if at < min_at:
        at = min_at
        notes.append("最早只能 30 分钟后")
    if at > max_at:
        at = max_at
        notes.append("最长只能 12 小时")

    # 闹钟排队：新定的不覆盖已经定好的（主人让她 22:16 醒，不能被她 20:52
    # 顺手定的一只「明天早上」冲掉）。到点只取最早的。
    pending = _pending_of(data)
    pending.append({"at": at, "why": reason, "madeAt": now})
    pending.sort(key=lambda x: x["at"])
    data.update(
        {
            "at": pending[0]["at"],
            "why": pending[0]["why"],
            "madeAt": pending[0]["madeAt"],
            "madeBy": "her",
            "rest": False,
            "restSince": 0,
            "pending": pending,
        }
    )
    items.append(
        {
            "at": at,
            "why": reason,
            "madeAt": now,
            "day": day,
            "madeBy": "her",
            "kind": "alarm",
            "requested": int(target or 0),
            "clamped": notes,
        }
    )
    data["items"] = items[-50:]
    save(data)
    note = f"好，{_hhmm(at)} 叫醒你。为什么：{reason or '（没写）'}。"
    if notes:
        note += "（" + "，".join(notes) + "）"
    return {"ok": True, "kind": "alarm", "at": at, "note": note}


def consume_alarm(now_ms: int | None = None) -> dict | None:
    """闹钟到点 → 取走最早的那只，记录到点信息；没有待触发的返回 None。"""
    now = _now_ms(now_ms)
    data = load()
    pending = _pending_of(data)
    if not pending:
        return None
    info = {
        "at": pending[0]["at"],
        "why": pending[0].get("why") or "",
        "madeAt": pending[0].get("madeAt") or 0,
    }
    pending = pending[1:]
    data["pending"] = pending
    if pending:
        data["at"] = pending[0]["at"]
        data["why"] = pending[0].get("why") or ""
        data["madeAt"] = pending[0].get("madeAt") or 0
    else:
        data["at"] = 0
    data["lastFiredAt"] = now
    data["lastFiredWhy"] = info["why"]
    save(data)
    return info


def restore_alarm(info: dict) -> bool:
    """C-56：把 consume_alarm 取走的闹钟写回 pending。

    深醒真正开始前不取闹钟；取走后 _live_inner 抛异常/被取消时调用本函数，
    避免到点的那只钟永久丢失。
    """
    if not isinstance(info, dict):
        return False
    at = int(info.get("at") or 0)
    if not at:
        return False
    data = load()
    pending = _pending_of(data)
    item = {
        "at": at,
        "why": str(info.get("why") or ""),
        "madeAt": int(info.get("madeAt") or _now_ms(None)),
    }
    if not any(
        p.get("at") == item["at"] and (p.get("why") or "") == item["why"]
        for p in pending
    ):
        pending.append(item)
    pending.sort(key=lambda x: x["at"])
    data["pending"] = pending
    data["at"] = pending[0]["at"]
    data["why"] = pending[0].get("why") or ""
    data["madeAt"] = pending[0].get("madeAt") or 0
    save(data)
    return True


def extract_wish(text: str) -> str:
    """从她写的话里找「我想 20:30 再醒」这一行，返回时间短语。

    驱动路径（深醒/日记/周记）用的是 llm_generate，没有工具调用；
    所以那边改成让她在末尾单独写一行，由程序解析。找不到返回 ""。
    """
    for line in reversed(str(text or "").splitlines()):
        m = _WISH_RE.match(line)
        if not m:
            continue
        when = m.group(1).strip()
        if when and when not in ("现在", "马上", "立刻") and len(when) <= 30:
            return when
    return ""


def strip_wish_line(text: str) -> str:
    """把「我想 X 再醒」那一行从正文里去掉（草稿里不留指令痕迹）。"""
    lines = [
        line
        for line in str(text or "").splitlines()
        if not _WISH_RE.match(line)
    ]
    return "\n".join(lines).strip()
