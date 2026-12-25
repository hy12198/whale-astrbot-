"""只读审计鲸鲸当前记忆层、数据量、向量覆盖和最近注入。

C-74 P0 的入口脚本。默认不写数据库、不调模型、不重启任何进程；只读
`memory.db`、稳定事实、人物卡、长期档案和 AstrBot 日志，输出 JSON/Markdown 快照。

用法：
    python scripts/memory_audit.py
    python scripts/memory_audit.py --out-prefix state/memory-audit-20261225
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

ROOT = Path(r"D:\whale-astrbot")
DB = (
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_diary"
    / "data"
    / "memory.db"
)
STABLE_FACTS = ROOT / "plugins" / "astrbot_plugin_whale_diary" / "stable-facts.json"
PEOPLE_DIR = (
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_memory"
    / "data"
    / "people"
)
ARCHIVE = Path(r"D:\DeepSeekHarness\memory")
LOG = ROOT / "AstrBot" / "data" / "logs" / "astrbot.log"
ACCEPTANCE = ROOT / "scripts" / "memory_acceptance.py"

MASTER = "wxid_c5jpthmgpy6222"
OWNER_PRIVATE_TAIL = f"wechat:private:{MASTER}"
OWNER_SESSION_LIKE = f"%!{OWNER_PRIVATE_TAIL}"
OWNER_MIGRATED_SESSION = f"migrated:{MASTER}"
OWNER_COND = "(session LIKE ? OR session = ? OR session = ?)"
OWNER_COND_M = "(m.session LIKE ? OR m.session = ? OR m.session = ?)"
OWNER_ARGS = (OWNER_SESSION_LIKE, OWNER_PRIVATE_TAIL, OWNER_MIGRATED_SESSION)

BUDGETS = {"xingxi_chars": 1600, "whale_memory_chars": 900, "context_bus_chars": 14000}

_RE_TS = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d+)?)\]")
_RE_XINGXI = re.compile(r"\[xingxi\] 注入 (\d+) 字")
_RE_MEMORY = re.compile(r"\[whale-memory\] 命中 .*?注入 (\d+) 字")
_RE_DIARY_FACT = re.compile(r"\[whale-diary\] 注入事实卡 (\d+) 条")
_RE_CONTEXT = re.compile(
    r"\[context-bus\] system (\d+) → (\d+) 字，去重 (\d+) 段，同块头去重 (\d+) 段，"
    r"删块 (\d+) 个；预算 (\d+)，(预算内|超预算 (\d+) 字)"
)


def _ms_to_local(ms: Any) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ms) / 1000))
    except Exception:  # noqa: BLE001
        return ""


def _safe_stat(path: Path) -> dict[str, Any]:
    try:
        st = path.stat()
        return {
            "exists": True,
            "bytes": st.st_size,
            "mtime": _ms_to_local(st.st_mtime * 1000),
        }
    except OSError:
        return {"exists": False, "bytes": 0, "mtime": ""}


def _count_files(path: Path, pattern: str = "*") -> tuple[int, str, str]:
    if not path.exists():
        return 0, "", ""
    files = sorted(path.glob(pattern))
    names = [f.name for f in files]
    return len(files), (names[0] if names else ""), (names[-1] if names else "")


def _read_acceptance_count() -> int:
    try:
        tree = ast.parse(ACCEPTANCE.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return 0
    for node in tree.body:
        is_cases = (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "CASES" for t in node.targets)
        ) or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "CASES"
        )
        if is_cases and isinstance(node.value, (ast.List, ast.Tuple)):
            return len(node.value.elts)
    return 0


def _stable_facts() -> dict[str, Any]:
    try:
        data = json.loads(STABLE_FACTS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"exists": False, "count": 0, "keys": []}
    facts = data.get("facts") or []
    keys = []
    for fact in facts:
        keys.extend(str(k) for k in (fact.get("keys") or []))
    return {
        "exists": True,
        "count": len(facts),
        "keys": keys,
        "bytes": STABLE_FACTS.stat().st_size,
    }


def _people_cards() -> dict[str, Any]:
    if not PEOPLE_DIR.exists():
        return {"exists": False, "count": 0, "files": [], "owner_card": None}
    cards = []
    for path in sorted(PEOPLE_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        cards.append(
            {
                "file": path.name,
                "uid": str(data.get("uid") or ""),
                "name": str(data.get("name") or ""),
                "traits": len(data.get("traits") or []),
                "preferences": len(data.get("preferences") or []),
                "events": len(data.get("events") or []),
                "threads": len(data.get("threads") or []),
                "bytes": path.stat().st_size,
                "updatedAt": data.get("updatedAt"),
                "lastSeenAt": data.get("lastSeenAt"),
            }
        )
    owner = next((c for c in cards if c["uid"] == MASTER), None)
    if owner is None:
        owner = next((c for c in cards if c.get("name") == "02"), None)
    return {
        "exists": True,
        "count": len(cards),
        "cards": cards,
        "owner_card": owner,
        "total_traits": sum(c["traits"] for c in cards),
        "total_preferences": sum(c["preferences"] for c in cards),
        "total_events": sum(c["events"] for c in cards),
        "total_threads": sum(c["threads"] for c in cards),
    }


def _archive() -> dict[str, Any]:
    if not ARCHIVE.exists():
        return {"exists": False}
    card = ARCHIVE / "记忆卡.md"
    diaries = ARCHIVE / "微信日记"
    raw = ARCHIVE / "微信原始"
    bili = ARCHIVE / "B站日报"
    yearly = ARCHIVE / "年度摘要"
    archived = ARCHIVE / "归档"
    wechat_n, wechat_first, wechat_last = _count_files(diaries, "*.md")
    bili_n, bili_first, bili_last = _count_files(bili, "*.md")
    return {
        "exists": True,
        "memory_card": {
            "exists": card.exists(),
            "chars": len(card.read_text(encoding="utf-8")) if card.exists() else 0,
        },
        "wechat_diary_files": wechat_n,
        "wechat_diary_first": wechat_first,
        "wechat_diary_last": wechat_last,
        "wechat_raw_files": _count_files(raw, "*.md")[0],
        "bili_daily_files": bili_n,
        "bili_daily_first": bili_first,
        "bili_daily_last": bili_last,
        "yearly_summary_files": _count_files(yearly, "*.md")[0],
        "archived_files": sum(1 for p in archived.rglob("*") if p.is_file())
        if archived.exists()
        else 0,
    }


def _db() -> dict[str, Any]:
    out: dict[str, Any] = {"exists": DB.exists(), "path": str(DB)}
    if not DB.exists():
        return out
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        tables = [
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        units = con.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0]
        owner_units = con.execute(
            f"SELECT COUNT(*) FROM memory_units WHERE {OWNER_COND}", OWNER_ARGS
        ).fetchone()[0]
        latest = con.execute("SELECT MAX(at), MAX(day) FROM memory_units").fetchone()
        vectors = con.execute("SELECT COUNT(*) FROM memory_vectors").fetchone()[0]
        owner_vectors = con.execute(
            "SELECT COUNT(*) FROM memory_vectors v JOIN memory_units m ON m.id=v.unit_id "
            f"WHERE {OWNER_COND_M}",
            OWNER_ARGS,
        ).fetchone()[0]
        owner_missing_vectors = con.execute(
            "SELECT COUNT(*) FROM memory_units m LEFT JOIN memory_vectors v "
            f"ON v.unit_id=m.id WHERE {OWNER_COND_M} AND v.unit_id IS NULL",
            OWNER_ARGS,
        ).fetchone()[0]
        vector_updated = con.execute(
            "SELECT MAX(updated_at) FROM memory_vectors"
        ).fetchone()[0]
        diaries = con.execute(
            "SELECT COUNT(*), MIN(day), MAX(day), MAX(written_at) FROM diary_entries"
        ).fetchone()
        entities = con.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        relations = con.execute("SELECT COUNT(*) FROM relations").fetchone()[0]
        owner_by_source = [
            (str(r[0]), r[1])
            for r in con.execute(
                f"SELECT source, COUNT(*) FROM memory_units WHERE {OWNER_COND} "
                "GROUP BY source ORDER BY COUNT(*) DESC",
                OWNER_ARGS,
            )
        ]
        owner_by_day = [
            (str(r[0]), r[1])
            for r in con.execute(
                f"SELECT day, COUNT(*) FROM memory_units WHERE {OWNER_COND} "
                "GROUP BY day ORDER BY day DESC LIMIT 10",
                OWNER_ARGS,
            )
        ]
        out.update(
            {
                "tables": tables,
                "memory_units": units,
                "owner_units": owner_units,
                "non_owner_units": units - owner_units,
                "latest_at_ms": latest[0],
                "latest_at_local": _ms_to_local(latest[0]),
                "latest_day": latest[1],
                "owner_by_source": owner_by_source,
                "owner_by_day_top": owner_by_day,
                "memory_vectors": vectors,
                "owner_memory_vectors": owner_vectors,
                "owner_missing_vectors": owner_missing_vectors,
                "owner_vector_coverage": round(
                    (owner_vectors / owner_units) if owner_units else 0.0, 4
                ),
                "vector_updated_top": vector_updated,
                "diary_entries": diaries[0],
                "diary_first": diaries[1],
                "diary_last": diaries[2],
                "diary_written_top": _ms_to_local(diaries[3]),
                "entities": entities,
                "relations": relations,
            }
        )
    finally:
        con.close()
    return out


def _log_tail(lines: int = 20) -> dict[str, Any]:
    if not LOG.exists():
        return {"exists": False}
    try:
        with LOG.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 4_000_000))
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return {"exists": False}
    xingxi: list[dict[str, Any]] = []
    memory: list[dict[str, Any]] = []
    diary: list[dict[str, Any]] = []
    context: list[dict[str, Any]] = []
    for line in text.splitlines():
        ts_m = _RE_TS.match(line)
        if not ts_m:
            continue
        ts = ts_m.group(1)
        m = _RE_XINGXI.search(line)
        if m:
            xingxi.append({"ts": ts, "chars": int(m.group(1))})
            continue
        m = _RE_MEMORY.search(line)
        if m:
            memory.append({"ts": ts, "chars": int(m.group(1))})
            continue
        m = _RE_DIARY_FACT.search(line)
        if m:
            diary.append({"ts": ts, "fact_cards": int(m.group(1))})
            continue
        m = _RE_CONTEXT.search(line)
        if m:
            context.append(
                {
                    "ts": ts,
                    "before": int(m.group(1)),
                    "after": int(m.group(2)),
                    "dedupe_segments": int(m.group(3)),
                    "dedupe_heads": int(m.group(4)),
                    "dropped_blocks": int(m.group(5)),
                    "budget": int(m.group(6)),
                    "over_budget": bool(m.group(8)),
                    "over_budget_chars": int(m.group(8)) if m.group(8) else 0,
                }
            )
    return {
        "exists": True,
        "lines": lines,
        "xingxi": xingxi[-lines:],
        "whale_memory": memory[-lines:],
        "whale_diary": diary[-lines:],
        "context_bus": context[-lines:],
    }


def collect() -> dict[str, Any]:
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "read_only": True,
        "budgets": BUDGETS,
        "paths": {
            "memory_db": _safe_stat(DB),
            "stable_facts": _safe_stat(STABLE_FACTS),
            "people_dir": _safe_stat(PEOPLE_DIR),
            "archive": _safe_stat(ARCHIVE),
            "astrbot_log": _safe_stat(LOG),
        },
        "memory_db": _db(),
        "memory_acceptance_cases": _read_acceptance_count(),
        "stable_facts": _stable_facts(),
        "people": _people_cards(),
        "archive": _archive(),
        "recent_injections": _log_tail(),
    }


def _md(data: dict[str, Any]) -> str:
    db = data["memory_db"]
    people = data["people"]
    archive = data["archive"]
    recent = data["recent_injections"]
    lines = [
        "# 鲸鲸记忆系统 P0 快照",
        "",
        f"- 生成时间：{data['generated_at']}",
        f"- 只读审计：{data['read_only']}",
        f"- 当前预算常量：`{data['budgets']}`",
        "",
        "## 数据量",
        "",
        f"- `memory_units`：{db.get('memory_units')} 条（owner {db.get('owner_units')} / 非 owner {db.get('non_owner_units')}），最新 {db.get('latest_at_local')}（{db.get('latest_day')}）",
        f"- `memory_vectors`：{db.get('memory_vectors')} 条，owner 覆盖 {db.get('owner_memory_vectors')} 条（{db.get('owner_vector_coverage')}），owner 缺向量 {db.get('owner_missing_vectors')} 条",
        f"- `diary_entries`：{db.get('diary_entries')} 条（{db.get('diary_first')} → {db.get('diary_last')}）",
        f"- `entities` / `relations`：{db.get('entities')} / {db.get('relations')}",
        f"- 记忆验收固定题：{data['memory_acceptance_cases']} 题",
        "",
        "## Owner 记忆来源",
        "",
        f"- 来源：{db.get('owner_by_source')}",
        f"- 最近 10 天：{db.get('owner_by_day_top')}",
        "",
        "## 稳定事实 / 人物卡 / 档案",
        "",
        f"- 稳定事实：{data['stable_facts'].get('count')} 条，keys：{data['stable_facts'].get('keys')}",
        f"- 人物卡：{people.get('count')} 张，traits {people.get('total_traits')} / preferences {people.get('total_preferences')} / events {people.get('total_events')} / threads {people.get('total_threads')}",
        f"- owner 人物卡：{people.get('owner_card')}",
        f"- 记忆卡：{archive.get('memory_card')}",
        f"- 微信日记：{archive.get('wechat_diary_files')} 个（{archive.get('wechat_diary_first')} → {archive.get('wechat_diary_last')}）；B站日报：{archive.get('bili_daily_files')} 个（最新 {archive.get('bili_daily_last')}）",
        "",
        "## 最近注入日志",
        "",
        f"- `xingxi` 最近：{recent.get('xingxi')}",
        f"- `whale-memory` 最近：{recent.get('whale_memory')}",
        f"- `whale-diary` 最近：{recent.get('whale_diary')}",
        f"- `context-bus` 最近：{recent.get('context_bus')}",
        "",
        "> 本报告不包含原始聊天内容；只读，不改数据库、不调模型、不重启。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--out-prefix",
        default=f"state/memory-audit-{time.strftime('%Y%m%d-%H%M%S')}",
    )
    args = parser.parse_args(argv)
    data = collect()
    prefix = Path(args.out_prefix)
    if not prefix.is_absolute():
        prefix = ROOT / prefix
    prefix.parent.mkdir(parents=True, exist_ok=True)
    json_path = prefix.with_suffix(".json")
    md_path = prefix.with_suffix(".md")
    json_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    md_path.write_text(_md(data), encoding="utf-8")
    print(json_path)
    print(md_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
