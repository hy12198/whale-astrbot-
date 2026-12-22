"""把新家 AstrBot 的微信对话导出成「星汐档案」格式（微信日记 + 微信原始）。

背景（2026-12-13 审计 P0-2）：
    旧导出器 `D:\\whale-girl\\data\\xingxi-bridge\\sync.js` 读的是**旧家内核**的
    `data/memory/chats/<hash>/messages.jsonl`。旧家内核已停，所以它每 10 分钟
    导出的都是同一份 432 条快照——`微信日记` 最新停在 12-07，之后一片空白。

    新家的消息在 `AstrBot/data/data_v4.db` 的 `platform_message_history` 表里
    （platform_id=webchat；真实会话的 user_id 形如 `wechat:private:wxid_xxx`）。
    只导主人自己的精确 user_id（`OWNER_USER_ID`），测试探针会话
    （selftest/conc/relay-selftest/c26-test/perf 等）不进长期档案；
    主人打出的 `/` 命令及其紧跟的机器人回执也跳过（是操作，不是聊天）。

产物（与旧格式逐字对齐）：
    <archive>/微信日记/YYYY-MM-DD.md   按小时分段的摘录（有行数/字数上限）
    <archive>/微信原始/YYYY-MM-DD.txt  当天原话（不截断）

稳定性约定（照抄旧导出器，避免倒退）：
    - 原子写（临时文件 + rename）；
    - **只增不减**：目标文件已存在且旧内容更长/更多条时，保留旧文件；
    - 幂等：内容没变不重写（mtime 不动）；
    - 单天解析失败只影响那一天。

用法：
    python scripts/export_wechat_memory.py --dry-run
    python scripts/export_wechat_memory.py
    python scripts/export_wechat_memory.py --since 2026-12-08
    python scripts/export_wechat_memory.py --since 2026-12-09 --rebuild   # 一次性清理历史污染
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
DB = ROOT / "AstrBot" / "data" / "data_v4.db"
ARCHIVE = Path(r"D:\DeepSeekHarness\memory")
DIARY_DIR = ARCHIVE / "微信日记"
RAW_DIR = ARCHIVE / "微信原始"
LOG = ROOT / "logs" / "export-wechat-memory.log"

TZ = timezone(timedelta(hours=8))
MASTER_NAME = "02"
BOT_NAME = "小鲸鱼（Whaley）"
# 只导出主人自己的私聊：DB 里 user_id 形如 `wechat:private:<wxid>`；测试探针会话
# （selftest/conc/relay-selftest/c26-test/perf 等）不是主人的对话，不能进长期档案。
MASTER_WXID = "wxid_c5jpthmgpy6222"
OWNER_USER_ID = f"wechat:private:{MASTER_WXID}"
MAX_LINES_PER_DAY = 200
MAX_CHARS_PER_LINE = 240
# 同一条用户消息会被 AstrBot 每个 turn 重放一次；窗口内相同文本只留第一条
DEDUP_WINDOW_S = 300

# 12-07 及以前是旧家内核导出的完整版（新库只从 12-07 12:19 才开始有数据，
# 直接覆盖会丢掉上午的对话）。这两天之后才归新导出器管。
CUTOVER_DAY = "2026-12-08"

STICKER_MARK = __import__("re").compile(r"\[\[sticker:[^\]]*\]\]")


@dataclass(frozen=True)
class Line:
    at: datetime  # 本地时间
    who: str  # MASTER_NAME / BOT_NAME
    text: str


def clean(text: str) -> str:
    text = STICKER_MARK.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(
        ch for ch in text if ch >= " " or ch in "\n\t"
    )
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(line for line in lines if line).strip()


def one_line(text: str) -> str:
    return text.replace("\n", " ⏎ ")


def clip(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars else text[:max_chars] + "…"


def parse_content(raw: str) -> tuple[str, str] | None:
    """返回 (role, text)。role: 'user' / 'bot'。解析不了返回 None。"""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    kind = data.get("type")
    if kind not in ("user", "bot"):
        return None
    parts = []
    for part in data.get("message") or []:
        if not isinstance(part, dict):
            continue
        ptype = part.get("type")
        if ptype == "plain":
            parts.append(str(part.get("text") or ""))
        # think / reasoning / tool_call 一律不进日记
    text = clean("\n".join(parts))
    if not text:
        return None
    return kind, text


def load_lines(since: str = "", db_path: Path | None = None, owner_user_id: str | None = None) -> list[Line]:
    db = DB if db_path is None else db_path
    owner = OWNER_USER_ID if owner_user_id is None else owner_user_id
    if not db.exists():
        raise SystemExit(f"找不到数据库：{db}")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            """
            SELECT created_at, sender_id, content, user_id
            FROM platform_message_history
            WHERE user_id = ?
            ORDER BY id
            """,
            (owner,),
        ).fetchall()
    finally:
        con.close()

    out: list[Line] = []
    last_by_who: dict[str, tuple[str, datetime]] = {}
    # 主人打出的 `/` 命令（/wants、/reset、/whale …）是操作指令，不是聊天；
    # 连同它紧跟的机器人回执（2 分钟内）一起跳过，别让测试/命令回复进长期档案。
    # 之后的提醒/主动搭话（可能也是 bot 行）不受影响。
    awaiting_command_reply: datetime | None = None
    for row in rows:
        parsed = parse_content(row["content"] or "")
        if not parsed:
            continue
        kind, text = parsed
        try:
            ts = datetime.fromisoformat(str(row["created_at"])).replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            continue
        at = ts.astimezone(TZ)
        if since and at.strftime("%Y-%m-%d") < since:
            continue
        if kind == "user" and text.startswith("/"):
            awaiting_command_reply = at
            continue
        if kind == "user":
            awaiting_command_reply = None
        elif awaiting_command_reply is not None:
            if (at - awaiting_command_reply).total_seconds() <= 120:
                continue
            awaiting_command_reply = None
        who = MASTER_NAME if kind == "user" else BOT_NAME

        # 去重：主人同一条话被重放多次（每个 turn 一遍）
        prev = last_by_who.get(who)
        if prev is not None:
            prev_text, prev_at = prev
            if (
                kind == "user"
                and prev_text == text
                and abs((at - prev_at).total_seconds()) <= DEDUP_WINDOW_S
            ):
                continue
        last_by_who[who] = (text, at)
        out.append(Line(at=at, who=who, text=text))
    return out


def render_diary(day: str, lines: list[Line], raw_name: str) -> str:
    shown = lines[-MAX_LINES_PER_DAY:]
    by_hour: dict[str, list[Line]] = {}
    for line in shown:
        by_hour.setdefault(line.at.strftime("%H:00"), []).append(line)

    buf = [
        f"# {day}",
        "",
        f"> 微信 · 私聊 · {len(lines)} 条 · 完整原话见 `{raw_name}`",
        "",
    ]
    for hour in sorted(by_hour):
        end = f"{int(hour[:2]) + 1:02d}:00"
        end = "24:00" if end == "24:00" else end
        buf.append(f"## {hour}–{end}")
        buf.append("")
        for line in by_hour[hour]:
            buf.append(f"- **{line.who}**：{clip(one_line(line.text), MAX_CHARS_PER_LINE)}")
        buf.append("")
    return "\n".join(buf).rstrip() + "\n"


def render_raw(day: str, lines: list[Line]) -> str:
    buf = []
    for line in lines:
        buf.append(f"[{line.at.strftime('%Y-%m-%d %H:%M:%S')}] {line.who}：{line.text}")
    return "\n".join(buf).rstrip() + "\n"


def atomic_write(path: Path, content: str) -> bool:
    """写文件；内容没变返回 False（不动 mtime）。"""
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == content:
                return False
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return True


def count_bullets(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.startswith("- **"))


def log_line(msg: str) -> None:
    """计划任务用 pythonw 跑，没有控制台；这行是唯一的事后证据。"""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {msg}\n")
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--since", default="", help="只导这一天及之后（YYYY-MM-DD）")
    parser.add_argument(
        "--allow-early",
        action="store_true",
        help="允许导出 CUTOVER_DAY 之前的日期（旧家没导过的那些天）",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="忽略「只增不减」保护，用当前库重写所选日期（清理历史污染时一次性用）",
    )
    args = parser.parse_args(argv)

    lines = load_lines(args.since)
    if not lines:
        print("没有可导出的微信消息")
        return 0

    days: dict[str, list[Line]] = {}
    for line in lines:
        days.setdefault(line.at.strftime("%Y-%m-%d"), []).append(line)

    DIARY_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)

    written = 0
    skipped = 0
    for day in sorted(days):
        if day < CUTOVER_DAY and not args.allow_early:
            skipped += 1
            continue
        day_lines = days[day]
        diary_path = DIARY_DIR / f"{day}.md"
        raw_path = RAW_DIR / f"{day}.txt"
        diary = render_diary(day, day_lines, f"微信原始/{day}.txt")
        raw = render_raw(day, day_lines)

        # 只增不减：旧文件更完整就留着（12-07 及以前是旧家导出的完整版）；
        # --rebuild 显式绕过（清理探测会话/命令回复造成的历史污染时用）。
        old_diary = diary_path.read_text(encoding="utf-8") if diary_path.exists() else ""
        if not args.rebuild and old_diary and count_bullets(old_diary) >= count_bullets(diary):
            skipped += 1
            continue

        if args.dry_run:
            print(f"[dry] {day}: {len(day_lines)} 条 → {diary_path.name}")
            written += 1
            continue
        if atomic_write(diary_path, diary):
            written += 1
        if args.rebuild or not raw_path.exists() or len(raw) >= len(raw_path.read_text(encoding="utf-8")):
            atomic_write(raw_path, raw)

    print(
        f"{'[dry] ' if args.dry_run else ''}"
        f"days={len(days)} lines={len(lines)} written={written} skipped={skipped}"
    )
    if not args.dry_run:
        log_line(
            f"ok days={len(days)} lines={len(lines)} written={written} skipped={skipped}"
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        log_line(f"FAIL {type(exc).__name__}: {exc}")
        raise
