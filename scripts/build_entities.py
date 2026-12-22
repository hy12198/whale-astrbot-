"""P4-2 / 任务书 C4 的 MVP：实体表 + 关系边（不上图库）。

不调 LLM（省 token、可重跑），先用「已知称呼 + 共现」把骨架立起来：
  1. `entities`：名字、别名、kind、首末次出现、提及次数
  2. `relations`：两个实体在同一条 memory_unit 里共现 → 一条边（带证据 unit id）
以后接 LLM 抽取只要往这两张表里补，不用改结构。

用法：
    python scripts/build_entities.py --dry-run     # 只看会写什么
    python scripts/build_entities.py --rebuild     # 清空 entities/relations 后重建
    python scripts/build_entities.py               # 增量写（先备份 memory.db）

2026-12-23 C-60：只从主人私聊会话的 memory_units 构建，排除 care/ask/probe/测试行。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
DB = ROOT / "AstrBot" / "data" / "plugins" / "astrbot_plugin_whale_diary" / "data" / "memory.db"
BACKUP = ROOT / "backup"
MASTER_WXID = "wxid_c5jpthmgpy6222"
OWNER_PRIVATE_TAIL = f"wechat:private:{MASTER_WXID}"
OWNER_SESSION_LIKE = f"%!{OWNER_PRIVATE_TAIL}"
OWNER_MIGRATED_SESSION = f"migrated:{MASTER_WXID}"
OWNER_SESSION_COND = "(session LIKE ? OR session = ? OR session = ?)"
OWNER_SESSION_ARGS = (OWNER_SESSION_LIKE, OWNER_PRIVATE_TAIL, OWNER_MIGRATED_SESSION)

# 已知称呼 → 规范名。别名之间互相关联。
# 注意别放「你」这种泛称：它每句话都有，会把 mentions 刷成假数据（实测 808 次）。
KNOWN = {
    "02": ["02", "主人"],
    "鲸鲸": ["鲸鲸", "小鲸鱼", "Whaley", "大肥鱼"],
    "deepseek": ["deepseek", "DeepSeek"],
}

DDL = """
CREATE TABLE IF NOT EXISTS entities (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE,
  aliases TEXT,
  kind TEXT,
  first_seen TEXT,
  last_seen TEXT,
  mentions INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS relations (
  id INTEGER PRIMARY KEY,
  src TEXT,
  dst TEXT,
  kind TEXT,
  evidence_unit_id INTEGER,
  ts TEXT,
  UNIQUE(src, dst, kind)
);
"""


def backup_db() -> Path:
    BACKUP.mkdir(parents=True, exist_ok=True)
    target = BACKUP / f"pre-entities-{time.strftime('%Y%m%d-%H%M%S')}"
    target.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    dst = sqlite3.connect(target / "memory.db")
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    return target


def build(
    con: sqlite3.Connection, known: dict[str, list[str]], rebuild: bool = False
) -> dict:
    con.executescript(DDL)
    if rebuild:
        con.execute("DELETE FROM relations")
        con.execute("DELETE FROM entities")
    rows = con.execute(
        "SELECT id, day, user_msg, reply FROM memory_units WHERE "
        + OWNER_SESSION_COND
        + " ORDER BY at",
        OWNER_SESSION_ARGS,
    ).fetchall()

    stats: dict[str, dict] = {}
    for name, aliases in known.items():
        stats[name] = {"aliases": aliases, "days": [], "mentions": 0}

    edges: dict[tuple[str, str], tuple[str, int]] = {}
    for uid, day, user_msg, reply in rows:
        text = f"{user_msg or ''} {reply or ''}"
        present: list[str] = []
        for name, aliases in known.items():
            hits = sum(text.count(a) for a in aliases)
            if hits:
                stats[name]["mentions"] += hits
                stats[name]["days"].append(day)
                present.append(name)
        # 两个实体同一条消息里出现 = 一条共现边
        for i in range(len(present)):
            for j in range(i + 1, len(present)):
                key = (present[i], present[j])
                edges.setdefault(key, (day, uid))

    now = time.strftime("%Y-%m-%d")
    for name, st in stats.items():
        days = st["days"]
        con.execute(
            "INSERT INTO entities(name, aliases, kind, first_seen, last_seen, mentions) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
            "aliases=excluded.aliases, kind=excluded.kind, "
            "mentions=excluded.mentions, first_seen=excluded.first_seen, last_seen=excluded.last_seen",
            (
                name,
                ",".join(st["aliases"]),
                "person",
                min(days) if days else "",
                max(days) if days else "",
                st["mentions"],
            ),
        )
    for (a, b), (day, uid) in edges.items():
        con.execute(
            "INSERT OR IGNORE INTO relations(src, dst, kind, evidence_unit_id, ts) "
            "VALUES(?,?,?,?,?)",
            (a, b, "co_occurs", uid, day or now),
        )
    con.commit()
    return {"entities": len(stats), "relations": len(edges), "units": len(rows)}


def find_entities(query: str, limit: int = 5) -> list[dict]:
    """给 xingxi 检索段用：按名字/别名命中实体，并把它的边带出来。"""
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("SELECT * FROM entities").fetchall()
        hit = [
            dict(r)
            for r in rows
            if query and (query in str(r["name"]) or query in str(r["aliases"]))
        ][:limit]
        for h in hit:
            h["relations"] = [
                dict(r)
                for r in con.execute(
                    "SELECT dst, kind, ts FROM relations WHERE src=? LIMIT 5", (h["name"],)
                )
            ]
        return hit
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--rebuild", action="store_true")
    args = ap.parse_args(argv)
    if not DB.exists():
        print("memory.db 不存在")
        return 2
    if args.dry_run:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        n = con.execute(
            "SELECT COUNT(*) FROM memory_units WHERE " + OWNER_SESSION_COND,
            OWNER_SESSION_ARGS,
        ).fetchone()[0]
        con.close()
        print(f"[dry] 会扫 {n} 条主人私聊记忆单元，建 {len(KNOWN)} 个实体")
        return 0
    bak = backup_db()
    con = sqlite3.connect(DB)
    try:
        out = build(con, KNOWN, rebuild=args.rebuild)
    finally:
        con.close()
    print(f"备份：{bak.name}")
    print(f"实体 {out['entities']} 个，关系 {out['relations']} 条，扫了 {out['units']} 条记忆")
    print("查「大肥鱼」：", [h["name"] for h in find_entities("大肥鱼")])
    return 0


if __name__ == "__main__":
    sys.exit(main())
