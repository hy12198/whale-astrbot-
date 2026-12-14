"""一次性迁移：把膨胀的 工作计划.md 切成「状态表 + 归档表」。

规则（docs/提示词-计划表治理-2026-12-13.md）：
  待做 / 进行中 / 待验收 / 已闭环 / 已归档
  - 有证据的完成项 → 已闭环（填闭环日）
  - 只有「代码完成」没证据 → 待验收
  - 已闭环且过了冷却期 → 计划归档.md
  - 流水账（本轮执行顺序/记录/终验）→ 归档

用法：
    python scripts/migrate_plan.py --dry-run
    python scripts/migrate_plan.py
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLAN = ROOT / "docs" / "工作计划.md"
ARCHIVE = ROOT / "docs" / "计划归档.md"

# 统一按 M 档（7 天）冷却：旧表没有规模字段，不臆造分档
COOLDOWN_DAYS = 7
ID_RE = re.compile(r"^[A-Z]{1,2}-?\d+$")
DATE_RE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")

CLOSED_WORDS = (
    "已完成", "已解决", "已查清", "已评估", "已修复", "已修", "已备份",
    "已验证", "已处理", "已确认", "已完成", "已闭环", "有 bug",
)
OPEN_WORDS = ("待做", "进行中", "部分完成", "暂搁置", "未做", "有 bug", "待验收")


def parse_rows(lines: list[str]) -> list[dict]:
    rows: list[dict] = []
    for line in lines:
        s = line.strip()
        if not s.startswith("|") or s.startswith("|---") or "---|" in s:
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 3:
            continue
        raw_id = cells[0].strip("* ").strip()
        if not ID_RE.match(raw_id):
            continue
        tail = cells[-1]
        marks = re.findall(r"【([^】]+)】", tail)
        status_raw = marks[-1] if marks else ""
        # 证据 = 最后一个 【】 之后的文字
        evidence = tail[tail.rfind("】") + 1:].strip() if "】" in tail else tail
        # 有些行的目标里带 【】，取最后一个
        rows.append(
            {
                "id": raw_id,
                "goal": cells[1][:80],
                "basis": cells[2] if len(cells) > 2 else "",
                "verify": cells[3] if len(cells) > 4 else "",
                "status_raw": status_raw,
                "evidence": evidence[:200],
                "line": line,
            }
        )
    return rows


def classify(row: dict) -> tuple[str, str]:
    """返回 (状态, 闭环日)。"""
    raw = row["status_raw"]
    m = DATE_RE.search(raw) or DATE_RE.search(row["evidence"])
    day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else "2026-12-13"
    if any(w in raw for w in CLOSED_WORDS):
        return "已闭环", day
    if "部分完成" in raw or "进行中" in raw:
        return "进行中", ""
    if "暂搁置" in raw or "有 bug" in raw:
        return "进行中", ""
    if "待做" in raw or "未做" in raw:
        return "待做", ""
    if any(w in row["evidence"] for w in ("已", "完成")):
        return "已闭环", day
    return "待做", ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    lines = PLAN.read_text(encoding="utf-8").splitlines()
    rows = parse_rows(lines)
    seen: dict[str, dict] = {}
    for r in rows:
        st, day = classify(r)
        # 同一 ID 多条：保留最“靠后”的状态（后写的通常是更新）
        if r["id"] in seen and seen[r["id"]]["status"] == "已闭环":
            continue
        seen[r["id"]] = {**r, "status": st, "closed": day}

    closed = [r for r in seen.values() if r["status"] == "已闭环"]
    open_rows = [r for r in seen.values() if r["status"] != "已闭环"]
    print(f"解析 {len(rows)} 行 → 去重后 {len(seen)} 条")
    print(f"  已闭环 {len(closed)} | 待做/进行中 {len(open_rows)}")
    for r in open_rows:
        print(f"  [{r['status']}] {r['id']}  {r['goal'][:50]}")
    if args.dry_run:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
