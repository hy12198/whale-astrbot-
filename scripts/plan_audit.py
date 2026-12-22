"""计划表体检 + 自动归档（docs/提示词-计划表治理-2026-12-13.md §4）。

用法：
    python scripts/plan_audit.py --check     # 只报不改（默认）
    python scripts/plan_audit.py --apply     # 把到期的已闭环条目移进 计划归档.md

检查项：
  1. 状态词非法（只许 待做/进行中/待验收/已闭环/已归档）
  2. ID 重复（含 M-1a / D4-v 这类带后缀的 ID）
  3. 计划表正文膨胀（>200 行；§5 文档地图 / §6 历史流水不计）
  4. 冷却到期未归档
  5. 归档文件缺失
  6. 主表已闭环条数 > 未闭环条数（提示归档旧条目）

C-54（audit-ops P2-3）：到期日按 ISO 日期解析；“主表闭环”是人工占位符，
不参与自动归档也不当日期比较。apply 只动 §4，先跑 check，写盘用临时文件 +
原子替换，失败回滚。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLAN = ROOT / "docs" / "工作计划.md"
ARCHIVE = ROOT / "docs" / "计划归档.md"

LEGAL = {"待做", "进行中", "待验收", "已闭环", "已归档"}
COOLDOWN_DAYS = 7
MAX_LINES = 200  # 2026-12-14 主人拍板：150 → 200（只放宽上限，不改表结构）
ID_RE = re.compile(r"^[A-Z]{1,2}-?\d+(?:-[a-z]|[a-z])?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATUS_RE = re.compile(
    r"^(待做|进行中|待验收|已闭环|已归档)(?:$|[\s（(：:，,。；;、])"
)
MANUAL_DUE = "主表闭环"


def today() -> str:
    return time.strftime("%Y-%m-%d")


def _section_no(section: str) -> str:
    m = re.match(r"^\s*(\d+)\b", section)
    return m.group(1) if m else ""


def _status_of(cells: list[str]) -> str:
    for c in reversed(cells):
        m = STATUS_RE.match(c)
        if m:
            return m.group(1)
    return ""


def _parse_date(raw: str) -> str | None:
    """严格解析 ISO 日期；不是合法日期返回 None。"""
    if not DATE_RE.match(raw):
        return None
    try:
        t = time.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return None
    return time.strftime("%Y-%m-%d", t) if raw == time.strftime("%Y-%m-%d", t) else None


def parse(plan_text: str) -> dict:
    lines = plan_text.splitlines()
    section = ""
    open_rows: list[dict] = []
    cooldown: list[dict] = []
    bad_due: list[tuple[str, str]] = []
    ids: dict[str, int] = {}
    body_lines = len(lines)

    for idx, line in enumerate(lines):
        s = line.strip()
        if re.match(r"^##\s+5\b", s):
            # §5 文档地图 / §6 历史流水只读，不计入「计划表正文」行数
            body_lines = idx
            break

    for idx, line in enumerate(lines):
        s = line.strip()
        m = re.match(r"^##\s+(.+)$", s)
        if m:
            section = m.group(1).strip()
            continue
        if not s.startswith("|") or s.startswith("|---") or "---|" in s:
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        raw_id = cells[0].strip("* ").strip()
        if not ID_RE.match(raw_id):
            continue
        ids[raw_id] = ids.get(raw_id, 0) + 1
        sec = _section_no(section)
        if sec == "4":
            # 冷却中：| ID | 一句话 | 闭环日 | 到期 |
            if len(cells) >= 4:
                due_raw = cells[3]
                due_date: str | None = None
                manual = due_raw == MANUAL_DUE
                if not manual:
                    due_date = _parse_date(due_raw)
                    if due_date is None:
                        bad_due.append((raw_id, due_raw))
                cooldown.append(
                    {
                        "id": raw_id,
                        "goal": cells[1],
                        "closed": cells[2],
                        "due": due_raw,
                        "due_date": due_date,
                        "manual": manual,
                    }
                )
        else:
            open_rows.append(
                {
                    "id": raw_id,
                    "goal": cells[1][:40],
                    "status": _status_of(cells),
                    "section": sec,
                }
            )

    return {
        "lines": len(lines),
        "body_lines": body_lines,
        "ids": ids,
        "open": open_rows,
        "cooldown": cooldown,
        "bad_due": bad_due,
        "manual_due": sum(1 for c in cooldown if c["manual"]),
    }


def check() -> int:
    text = PLAN.read_text(encoding="utf-8")
    info = parse(text)
    errors: list[str] = []
    warns: list[str] = []

    dup = [k for k, v in info["ids"].items() if v > 1]
    if dup:
        errors.append(f"ID 重复：{', '.join(dup)}")

    bad = [r for r in info["open"] if r["status"] not in LEGAL]
    if bad:
        errors.append(
            "状态词非法：" + ", ".join(f"{r['id']}={r['status'] or '(空)'}" for r in bad[:6])
        )
    bad_due = info.get("bad_due", [])
    if bad_due:
        errors.append(
            "冷却到期不是日期（应为 YYYY-MM-DD 或 主表闭环）："
            + ", ".join(f"{rid}={raw}" for rid, raw in bad_due[:6])
        )

    t = today()
    due = [c for c in info["cooldown"] if c["due_date"] and c["due_date"] <= t]
    near = [
        c
        for c in info["cooldown"]
        if c["due_date"] and c["due_date"] > t and c["due_date"] <= _plus(t, 3)
    ]
    if due:
        warns.append(f"该归档 {len(due)} 条：{', '.join(c['id'] for c in due)}")
    if near:
        warns.append(f"3 天内到期 {len(near)} 条：{', '.join(c['id'] for c in near)}")

    if info["body_lines"] > MAX_LINES:
        errors.append(
            f"计划表正文 {info['body_lines']} 行 > {MAX_LINES} 行上限"
            "（§5 文档地图 / §6 历史流水不计）"
        )
    if not ARCHIVE.exists():
        errors.append("缺少 docs/计划归档.md")

    done = sum(1 for r in info["open"] if r["status"] in ("已闭环", "已归档"))
    pending = len(info["open"]) - done
    if done > pending:
        warns.append(
            f"主表已闭环 {done} 条 > 未闭环 {pending} 条，建议归档旧条目"
        )

    print(
        f"PLAN {info['lines']} 行（正文 {info['body_lines']}）/ "
        f"{len(info['ids'])} 条 / 冷却中 {len(info['cooldown'])} 条"
        f"（主表闭环占位 {info.get('manual_due', 0)}）"
    )
    if errors:
        print(f"ERROR  {len(errors)} 个：")
        for e in errors:
            print("  -", e)
    if warns:
        print(f"WARN   {len(warns)} 个：")
        for w in warns:
            print("  -", w)
    if not errors and not warns:
        print("OK     没有问题")
    return 1 if errors else 0


def _plus(day: str, n: int) -> str:
    t = time.strptime(day, "%Y-%m-%d")
    return time.strftime("%Y-%m-%d", time.localtime(time.mktime(t) + n * 86400))


def _atomic_write(path: Path, text: str) -> None:
    """先写同目录临时文件，再原子替换；失败清掉临时文件。"""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _insert_archive_rows(archive: str, month: str, rows: list[str]) -> str:
    heading = f"## {month}"
    idx = archive.find(heading)
    if idx < 0:
        archive = (
            archive.rstrip()
            + f"\n\n{heading}\n\n| ID | 一句话 | 闭环日 | 证据 |\n|---|---|---|---|\n"
        )
        idx = archive.find(heading)
    nxt = archive.find("\n## ", idx + 1)
    head = archive[: nxt if nxt > 0 else len(archive)].rstrip()
    tail = archive[nxt:] if nxt > 0 else ""
    return head + "\n" + "\n".join(rows) + "\n" + tail


def apply() -> int:
    # C-54：先校验；有 ERROR 就绝不写盘，避免把重复 ID 或非法行一起搬走。
    if check() != 0:
        print("检查未通过，未执行归档。")
        return 1

    text = PLAN.read_text(encoding="utf-8")
    lines = text.splitlines()
    info = parse(text)
    t = today()
    due_entries = [
        c for c in info["cooldown"] if c["due_date"] and c["due_date"] <= t
    ]
    if not due_entries:
        print("没有到期的条目")
        return 0
    due = {c["id"]: c for c in due_entries}

    archive = ARCHIVE.read_text(encoding="utf-8") if ARCHIVE.exists() else "# 计划归档\n"
    moved_by_month: dict[str, list[str]] = {}
    moved_ids: list[str] = []
    keep: list[str] = []
    section = ""
    for line in lines:
        s = line.strip()
        m = re.match(r"^##\s+(.+)$", s)
        if m:
            section = m.group(1).strip()
        if (
            s.startswith("|")
            and _section_no(section) == "4"
            and not s.startswith("|---")
            and "---|" not in s
        ):
            cells = [c.strip() for c in s.strip("|").split("|")]
            rid = cells[0].strip("* ").strip() if cells else ""
            if rid in due and len(cells) >= 4:
                month = due[rid]["due_date"][:7]
                row = f"| {rid} | {cells[1][:50]} | {cells[2]} | 主表冷却到期 |"
                moved_by_month.setdefault(month, []).append(row)
                moved_ids.append(rid)
                continue
        keep.append(line)

    if len(moved_ids) != len(due_entries):
        print(
            "归档中止：到期条目与实际移出的行数不一致 "
            f"({len(due_entries)} vs {len(moved_ids)})"
        )
        return 1

    for month in sorted(moved_by_month):
        archive = _insert_archive_rows(archive, month, moved_by_month[month])

    old_plan = text
    new_plan = "\n".join(keep).rstrip() + "\n"
    try:
        _atomic_write(PLAN, new_plan)
        try:
            _atomic_write(ARCHIVE, archive)
        except OSError:
            # 归档写失败：把已经替换的计划表还原；否则条目会只丢一半。
            try:
                _atomic_write(PLAN, old_plan)
            except OSError:
                pass
            raise
    except OSError as exc:
        print(f"归档写入失败，计划表已回滚：{exc}")
        return 1
    print(f"archived: {', '.join(sorted(moved_ids))} ({len(moved_ids)} 条)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    return apply() if args.apply else check()


if __name__ == "__main__":
    sys.exit(main())
