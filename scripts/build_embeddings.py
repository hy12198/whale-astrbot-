"""给 memory_units 预计算向量（智谱 embedding-3，2048 维）。

为什么要它：2-gram/单字匹配对「近义改写」无解——问「改人设」，记忆里写的是
「可以自己修改自己」，一个 bigram 都对不上。向量能把语义对上。

用法：
    python scripts/build_embeddings.py --dry-run
    python scripts/build_embeddings.py            # 增量：只补没算过的
    python scripts/build_embeddings.py --rebuild  # 全量重算（owner 行）
    python scripts/build_embeddings.py --prune    # 只删非 owner 向量，不算新向量

2026-12-23 C-61：只给主人私聊会话建向量；非 owner 向量可用 --prune 清掉。

产物：memory.db 里的 `memory_vectors(unit_id, dim, vec, updated_at)`，vec 是 float32 的 BLOB。
查询侧（whale_diary._search）失败/表不存在时会自动回退到 2-gram，不会把主流程带挂。
"""

from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import requests

ROOT = Path(r"D:\whale-astrbot")
DB = ROOT / "AstrBot" / "data" / "plugins" / "astrbot_plugin_whale_diary" / "data" / "memory.db"
KEY_FILE = ROOT / ".glm-key"
EMB_URL = "https://open.bigmodel.cn/api/paas/v4/embeddings"
MODEL = "embedding-3"
BATCH = 16
BACKUP = ROOT / "backup"

DDL = """
CREATE TABLE IF NOT EXISTS memory_vectors (
  unit_id TEXT PRIMARY KEY,
  dim INTEGER,
  vec BLOB,
  updated_at TEXT
);
"""

MASTER_WXID = "wxid_c5jpthmgpy6222"
OWNER_PRIVATE_TAIL = f"wechat:private:{MASTER_WXID}"
OWNER_SESSION_LIKE = f"%!{OWNER_PRIVATE_TAIL}"
OWNER_MIGRATED_SESSION = f"migrated:{MASTER_WXID}"
OWNER_SESSION_COND = "(session LIKE ? OR session = ? OR session = ?)"
OWNER_SESSION_ARGS = (OWNER_SESSION_LIKE, OWNER_PRIVATE_TAIL, OWNER_MIGRATED_SESSION)


def owner_rows(con: sqlite3.Connection) -> list[tuple]:
    return con.execute(
        "SELECT id, day, user_msg, reply FROM memory_units WHERE "
        + OWNER_SESSION_COND
        + " ORDER BY at",
        OWNER_SESSION_ARGS,
    ).fetchall()


def count_non_owner(con: sqlite3.Connection) -> int:
    try:
        return con.execute(
            "SELECT COUNT(*) FROM memory_vectors WHERE unit_id NOT IN "
            "(SELECT id FROM memory_units WHERE " + OWNER_SESSION_COND + ")",
            OWNER_SESSION_ARGS,
        ).fetchone()[0]
    except sqlite3.Error:
        return 0


def prune_non_owner(con: sqlite3.Connection) -> int:
    cur = con.execute(
        "DELETE FROM memory_vectors WHERE unit_id NOT IN "
        "(SELECT id FROM memory_units WHERE " + OWNER_SESSION_COND + ")",
        OWNER_SESSION_ARGS,
    )
    con.commit()
    return cur.rowcount


def backup_db() -> Path:
    BACKUP.mkdir(parents=True, exist_ok=True)
    bak = BACKUP / f"pre-vectors-{time.strftime('%Y%m%d-%H%M%S')}"
    bak.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    dst = sqlite3.connect(bak / "memory.db")
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    return bak


def key() -> str:
    return KEY_FILE.read_text(encoding="ascii").strip()


def embed(texts: list[str]) -> list[list[float]]:
    r = requests.post(
        EMB_URL,
        headers={"Authorization": f"Bearer {key()}", "Content-Type": "application/json"},
        json={"model": MODEL, "input": texts},
        timeout=120,
    )
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:160]}")
    data = r.json().get("data") or []
    return [d["embedding"] for d in data]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--prune", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)

    con = sqlite3.connect(DB)
    con.executescript(DDL)
    rows = owner_rows(con)
    bad = count_non_owner(con)
    done = set()
    if not args.rebuild:
        done = {r[0] for r in con.execute("SELECT unit_id FROM memory_vectors")}
    todo = [
        (uid, f"{day} {user_msg or ''} {reply or ''}".strip())
        for uid, day, user_msg, reply in rows
        if uid not in done
    ]
    if args.limit:
        todo = todo[: args.limit]
    print(
        f"共 {len(rows)} 条主人记忆，已有向量 {len(done)} 条，"
        f"待算 {len(todo)} 条，非 owner 向量 {bad} 条"
    )
    if args.dry_run:
        con.close()
        return 0
    if args.prune:
        bak = backup_db()
        removed = prune_non_owner(con)
        con.close()
        print(f"已清掉 {removed} 条非 owner 向量，备份 {bak.name}")
        return 0
    if not todo:
        if bad:
            bak = backup_db()
            removed = prune_non_owner(con)
            con.close()
            print(f"没有要新算的向量；已清掉 {removed} 条非 owner 向量，备份 {bak.name}")
            return 0
        con.close()
        return 0

    bak = backup_db()
    removed = prune_non_owner(con)
    if removed:
        print(f"顺手清掉 {removed} 条非 owner 向量")

    ok = 0
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    for i in range(0, len(todo), BATCH):
        chunk = todo[i : i + BATCH]
        try:
            vecs = embed([t for _uid, t in chunk])
        except Exception as exc:  # noqa: BLE001
            print(f"  批 {i//BATCH+1} 失败：{exc}")
            continue
        for (uid, _text), vec in zip(chunk, vecs):
            arr = np.asarray(vec, dtype=np.float32)
            con.execute(
                "INSERT OR REPLACE INTO memory_vectors(unit_id, dim, vec, updated_at) VALUES(?,?,?,?)",
                (uid, int(arr.size), arr.tobytes(), now),
            )
            ok += 1
        con.commit()
        print(f"  批 {i//BATCH+1}/{(len(todo)+BATCH-1)//BATCH} 完成（累计 {ok}）")
    con.close()
    print(f"完成：写入 {ok} 条向量，备份 {bak.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
