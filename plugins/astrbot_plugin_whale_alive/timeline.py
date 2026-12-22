"""时间线与浅醒（T-1）：程序写给她的「这一天发生过什么」。

红线（2026-12-15 主人拍板）：
  - 每 30 分钟一行，只记状态：时间 / 未读数 / 新标题（前 12 字）；
  - 主动搭话也写一行 `搭话`（C-29，由 relay 的 /api/care/sent 调 append 同格式），只记事实；
  - **不存消息正文**，也不调模型（浅醒 0 token）；
  - 对话桥最多注入 300 字，最近的时间优先；
  - 时间线里超过 1 小时的空白必须显式写「系统停过，这段时间是空的」，
    不然她又会说自己「一直在」。

文件：D:\\DeepSeekHarness\\memory\\timeline\\YYYY-MM-DD.md
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from pathlib import Path

TIMELINE_DIR = Path(r"D:\DeepSeekHarness\memory\timeline")

LIGHT_GAP_MIN = 30        # 两次浅醒至少隔 30 分钟
SLEEP_START_MIN = 0       # 00:00
SLEEP_END_MIN = 8 * 60    # 08:00 —— 浅醒不在睡眠窗内写
RECENT_HOURS = 6          # 对话桥只看最近 6 小时
INJECT_MAX_CHARS = 300    # 对话桥注入上限
BLANK_GAP_MIN = 60        # 空白达到 1 小时 → 显式标空白（记到分钟，正好 1h 也算）
TITLE_CHARS = 12          # B 站标题只留前 12 字
DAY_MAX_CHARS = 1500      # 一整天时间线（含重复浅醒按时间合并）的上限

_ENTRY_RE = re.compile(r"^-\s+(\d{1,2}):(\d{2})\s+(浅醒|深醒|搭话)｜(.*)$")


def _day(now_ms: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(now_ms / 1000))


def _hhmm(ms: int) -> str:
    return time.strftime("%H:%M", time.localtime(ms / 1000))


def timeline_path(day: str) -> Path:
    return TIMELINE_DIR / f"{day}.md"


def _ms_of(day: str, hh: int, mm: int) -> int:
    dt = datetime.strptime(f"{day} {hh:02d}:{mm:02d}", "%Y-%m-%d %H:%M")
    return int(dt.timestamp() * 1000)


def clean_title(title: str) -> str:
    """B 站标题是第三方文本：清洗、压成一行、只留前 12 字。"""
    t = re.sub(r"[\[\]【】\n\r\t]", " ", str(title or ""))
    t = " ".join(t.split())
    return t[:TITLE_CHARS]


def build_light_summary(
    unread: int,
    owner_count: int = 0,
    bili_new: list[str] | None = None,
    bili_ok: bool = True,
) -> str:
    """浅醒一行的摘要：只记计数，不记消息正文。"""
    unread = max(0, int(unread or 0))
    owner_count = max(0, int(owner_count or 0))
    if unread and owner_count:
        unread_part = f"未读 {unread}（主人 {owner_count}）"
    elif owner_count:
        unread_part = f"未读 {unread}（主人）"
    else:
        unread_part = f"未读 {unread}"

    titles = [clean_title(t) for t in (bili_new or []) if clean_title(t)]
    if not bili_ok:
        bili_part = "B站首页没刷"
    elif titles:
        shown = "、".join(titles[:2])
        bili_part = f"B站首页 {len(titles)} 条新（{shown}）"
    else:
        bili_part = "B站首页无新"
    return f"{unread_part}｜{bili_part}"


def append_entry(now_ms: int, kind: str, summary: str) -> str:
    """追加一行（追加写，不重写整个文件）。返回写入的那一行。"""
    now_ms = int(now_ms)
    day = _day(now_ms)
    summary = " ".join(str(summary or "").split()).strip()
    line = f"- {_hhmm(now_ms)} {kind}｜{summary}"
    path = timeline_path(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(f"# {day} 时间线\n\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as f:
        if path.stat().st_size and not _ends_with_newline(path):
            f.write("\n")
        f.write(line + "\n")
    return line


def _ends_with_newline(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            f.seek(-1, 2)
            return f.read(1) in (b"\n", b"\r")
    except OSError:
        return True


def parse_day(day: str) -> list[dict]:
    path = timeline_path(day)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict] = []
    for raw in text.splitlines():
        m = _ENTRY_RE.match(raw.strip())
        if not m:
            continue
        hh, mm, kind, summary = int(m.group(1)), int(m.group(2)), m.group(3), m.group(4)
        out.append(
            {
                "ts": _ms_of(day, hh, mm),
                "hhmm": f"{hh:02d}:{mm:02d}",
                "kind": kind,
                "summary": summary,
                "day": day,
            }
        )
    return out


def entries_since(now_ms: int, hours: float = RECENT_HOURS) -> list[dict]:
    """最近 N 小时的全部时间线条目（跨午夜读两个日文件）。"""
    now_ms = int(now_ms)
    start = now_ms - int(hours * 3600 * 1000)
    entries: list[dict] = []
    seen_days: set[str] = set()
    cursor = start
    while cursor <= now_ms:
        day = _day(cursor)
        if day not in seen_days:
            seen_days.add(day)
            entries.extend(e for e in parse_day(day) if start <= e["ts"] <= now_ms)
        # 每次跳到当天结束后的下一毫秒，最多两个文件（窗口 ≤ 24h）
        cursor = _ms_of(day, 23, 59) + 60_000
        if cursor <= start:
            cursor = (start // 86_400_000 + 1) * 86_400_000
    entries.sort(key=lambda e: e["ts"])
    return entries


def light_due(last_light_ms: int, now_ms: int | None = None) -> bool:
    """到点浅醒了吗：睡眠窗 00:00–08:00 不写；间隔 ≥ 30 分钟。"""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    minutes = time.localtime(now_ms / 1000).tm_hour * 60 + time.localtime(
        now_ms / 1000
    ).tm_min
    if minutes < SLEEP_END_MIN:
        return False
    last_light_ms = int(last_light_ms or 0)
    if last_light_ms <= 0:
        return True
    return now_ms - last_light_ms >= LIGHT_GAP_MIN * 60 * 1000


def count_entries(now_ms: int, hours: float = RECENT_HOURS) -> int:
    return len(entries_since(now_ms, hours))


def _duration_text(ms: int) -> str:
    mins = max(0, int(ms // 60000))
    h, m = divmod(mins, 60)
    if h and m:
        return f"{h} 小时 {m} 分"
    if h:
        return f"{h} 小时"
    return f"{m} 分钟"


def _render(e: dict) -> str:
    label = {
        "浅醒": "你睁过一下眼",
        "搭话": "你主动找主人",
    }.get(e.get("kind"), "你醒着")
    summary = str(e.get("summary") or "").replace("｜", " · ")
    return f"· {e['hhmm']} {label} · {summary}"


def compress_for_chat(
    now_ms: int | None = None,
    hours: float = RECENT_HOURS,
    max_chars: int = INJECT_MAX_CHARS,
    since_ms: int | None = None,
) -> str:
    """最近 N 小时时间线 → ≤ max_chars 的对话桥注入块。

    - 超过 1 小时的空白显式写「系统停过，这段时间是空的」；
    - 放不下时优先保留最近的条目（新的在前，旧的截掉）；
    - 没有任何记录时，也明确写这段是空的。
    """
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    window_start = now_ms - int(hours * 3600 * 1000)
    entries = entries_since(now_ms, hours)

    rows: list[tuple[str, str]] = []  # (kind, text), kind = entry / blank
    prev_ts: int | None = None
    for e in entries:
        if prev_ts is not None and e["ts"] - prev_ts >= BLANK_GAP_MIN * 60 * 1000:
            rows.append(
                (
                    "blank",
                    f"（{_hhmm(prev_ts)}–{e['hhmm']} 系统停过，这段时间是空的）",
                )
            )
        rows.append(("entry", _render(e)))
        prev_ts = e["ts"]

    if entries:
        last_ts = entries[-1]["ts"]
        if now_ms - last_ts >= BLANK_GAP_MIN * 60 * 1000:
            rows.append(
                (
                    "blank",
                    f"（{_hhmm(last_ts)}–{_hhmm(now_ms)} 系统停过，这段时间是空的）",
                )
            )
    else:
        rows.append(
            (
                "blank",
                f"（{_hhmm(window_start)}–{_hhmm(now_ms)} 系统停过，这段时间是空的）",
            )
        )

    since = int(since_ms) if since_ms else (entries[0]["ts"] if entries else window_start)
    since = max(since, window_start)
    header = f"【你刚不在的 {_duration_text(now_ms - since)}】"
    footer = (
        "（这段时间你只有上面这些记录；如实说“没醒”或“醒过一下”，不要编“在等你”；"
        "说到这段时间干了什么时逐条按上面说，记了的不能漏。）"
    )
    budget = max_chars - len(header) - len(footer) - 2
    if budget <= 0:
        return (header + "\n" + footer)[:max_chars]

    # 最近的优先：从后往前塞；一旦塞不下，更早的全部不要（不挑短的插队）
    kept: list[str] = []
    used = 0
    dropped = 0
    for _, text in reversed(rows):
        extra = len(text) + (1 if kept else 0)
        if used + extra > budget:
            dropped = len(rows) - len(kept)
            break
        kept.insert(0, text)
        used += extra
    if dropped:
        note = f"…更早的 {dropped} 条略"
        while kept and used + len(note) + 3 > budget:
            old = kept.pop(0)
            used -= len(old) + (1 if kept else 0)
        kept.insert(0, note)
    body = "\n".join(kept)
    return f"{header}\n{body}\n{footer}"[:max_chars]


def _is_idle_light(e: dict) -> bool:
    """浅醒且没有任何新东西（这种连续条目在整天视图里合并成一行时间点）。"""
    return (
        e.get("kind") == "浅醒"
        and str(e.get("summary") or "") == "未读 0｜B站首页无新"
    )


def compress_day_for_chat(
    now_ms: int | None = None,
    max_chars: int = DAY_MAX_CHARS,
    since_ms: int | None = None,
) -> str:
    """今天 00:00 到现在的时间线：不按 6 小时截，重复的「无新」浅醒只留时间点。"""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    day = _day(now_ms)
    start = _ms_of(day, 0, 0)
    entries = [e for e in parse_day(day) if start <= e["ts"] <= now_ms]
    if not entries:
        return ""

    rows: list[tuple[str, str]] = []
    idle_times: list[str] = []

    def flush_idle() -> None:
        if idle_times:
            rows.append(
                (
                    "idle",
                    "· "
                    + "、".join(idle_times)
                    + " 浅醒（未读 0、B站首页无新）",
                )
            )
            idle_times.clear()

    prev_ts: int | None = None
    for e in entries:
        if prev_ts is not None and e["ts"] - prev_ts >= BLANK_GAP_MIN * 60 * 1000:
            flush_idle()
            rows.append(
                (
                    "blank",
                    f"（{_hhmm(prev_ts)}–{e['hhmm']} 系统停过，这段时间是空的）",
                )
            )
        if _is_idle_light(e):
            idle_times.append(e["hhmm"])
        else:
            flush_idle()
            rows.append(("entry", _render(e)))
        prev_ts = e["ts"]
    flush_idle()
    if now_ms - entries[-1]["ts"] >= BLANK_GAP_MIN * 60 * 1000:
        rows.append(
            (
                "blank",
                f"（{_hhmm(entries[-1]['ts'])}–{_hhmm(now_ms)} 系统停过，这段时间是空的）",
            )
        )

    since_text = ""
    if since_ms:
        since = min(max(int(since_ms), start), now_ms)
        since_text = f"你刚不在的 {_duration_text(now_ms - since)}；"
    header = (
        f"【今天 {day} 的完整时间线（{since_text}程序记的事实，空白就是没记录）】"
    )
    footer = (
        "（上面是今天的事实记录：醒没醒、未读几条以它为准；"
        "说到自己今天做了什么、醒来过几次、有没有主动找过主人，按上面记的逐条说，记了的不能漏；"
        "感受和意义看日记，不要编没记录的时段。）"
    )
    budget = max_chars - len(header) - len(footer) - 2
    if budget <= 0:
        return (header + "\n" + footer)[:max_chars]

    kept: list[str] = []
    used = 0
    dropped = 0
    for _, text in reversed(rows):
        extra = len(text) + (1 if kept else 0)
        if used + extra > budget:
            dropped = len(rows) - len(kept)
            break
        kept.insert(0, text)
        used += extra
    if dropped:
        note = f"…更早的 {dropped} 条略"
        while kept and used + len(note) + 3 > budget:
            old = kept.pop(0)
            used -= len(old) + (1 if kept else 0)
        kept.insert(0, note)
    body = "\n".join(kept)
    return f"{header}\n{body}\n{footer}"[:max_chars]
