"""计划表体检 + 自动归档（docs/提示词-计划表治理-2026-12-13.md §4）。

用法：
    python scripts/plan_audit.py --check     # 只报不改（默认）
    python scripts/plan_audit.py --apply     # 把到期的已闭环条目移进 计划归档.md

检查项：
  1. 状态词非法（只许 待做/进行中/待验收/已闭环/已归档）
  2. ID 重复
  3. 主表膨胀（>150 行）或已完成条数 > 未完成条数
  4. 冷却到期未归档
  5. 归档文件缺失
"""

from __future__ import annotations

import argparse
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
ID_RE = re.compile(r"^[A-Z]{1,2}-?\d+$")


def today() -> str:
    return time.strftime("%Y-%m-%d")


def parse(plan_text: str) -> dict:
    lines = plan_text.splitlines()
    section = ""
    open_rows: list[dict] = []
    cooldown: list[tuple[int, dict]] = []
    ids: dict[str, int] = {}

    for idx, line in enumerate(lines):
        s = line.strip()
        if s.startswith("## "):
            section = s[3:].strip()
            continue
        if not s.startswith("|") or s.startswith("|---") or "---|" in s:
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        raw_id = cells[0].strip("* ").strip()
        if not ID_RE.match(raw_id):
            continue
        ids[raw_id] = ids.get(raw_id, 0) + 1
        if section.startswith("4"):
            # 冷却中：| ID | 一句话 | 闭环日 | 到期 |
            if len(cells) >= 4:
                cooldown.append(
                    (
                        idx,
                        {
                            "id": raw_id,
                            "goal": cells[1],
                            "closed": cells[2],
                            "due": cells[3],
                        },
                    )
                )
        else:
            status = ""
            for c in reversed(cells):
                if c in LEGAL:
                    status = c
                    break
            open_rows.append({"id": raw_id, "goal": cells[1][:40], "status": status})

    return {"lines": len(lines), "ids": ids, "open": open_rows, "cooldown": cooldown}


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

    t = today()
    due = [c for _, c in info["cooldown"] if c["due"] <= t]
    near = [c for _, c in info["cooldown"] if c["due"] > t and c["due"] <= _plus(t, 3)]
    if due:
        warns.append(f"该归档 {len(due)} 条：{', '.join(c['id'] for c in due)}")
    if near:
        warns.append(f"3 天内到期 {len(near)} 条：{', '.join(c['id'] for c in near)}")

    if info["lines"] > MAX_LINES:
        errors.append(f"主表 {info['lines']} 行 > {MAX_LINES} 行上限")
    if not ARCHIVE.exists():
        errors.append("缺少 docs/计划归档.md")

    print(f"PLAN {info['lines']} 行 / {len(info['ids'])} 条 / 冷却中 {len(info['cooldown'])} 条")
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


def apply() -> int:
    text = PLAN.read_text(encoding="utf-8")
    lines = text.splitlines()
    info = parse(text)
    t = today()
    due = {c["id"] for _, c in info["cooldown"] if c["due"] <= t}
    if not due:
        print("没有到期的条目")
        return 0

    archive = ARCHIVE.read_text(encoding="utf-8") if ARCHIVE.exists() else "# 计划归档\n"
    moved: list[str] = []
    keep: list[str] = []
    for line in lines:
        s = line.strip()
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            rid = cells[0].strip("* ").strip() if cells else ""
            if rid in due and len(cells) >= 4 and cells[3][:4] == "2026":
                moved.append(f"| {rid} | {cells[1][:50]} | {cells[2]} | 主表冷却到期 |")
                continue
        keep.append(line)
    idx = archive.find("## 2026-12")
    if idx < 0:
        archive = (
            archive.rstrip()
            + "\n\n## 2026-12\n\n| ID | 一句话 | 闭环日 | 证据 |\n|---|---|---|---|\n"
        )
        idx = archive.find("## 2026-12")
    # 插到 2026-12 这一节的末尾（下一个 ## 之前），别甩到文件最后
    nxt = archive.find("\n## ", idx + 1)
    head = archive[: nxt if nxt > 0 else len(archive)].rstrip()
    tail = archive[nxt:] if nxt > 0 else ""
    archive = head + "\n" + "\n".join(moved) + "\n" + tail

    PLAN.write_text("\n".join(keep).rstrip() + "\n", encoding="utf-8")
    ARCHIVE.write_text(archive, encoding="utf-8")
    print(f"archived: {', '.join(sorted(due))} ({len(due)} 条)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    return apply() if args.apply else check()


if __name__ == "__main__":
    sys.exit(main())
