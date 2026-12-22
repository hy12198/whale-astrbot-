"""C-61：向量构建只读主人私聊记忆，并能清掉非 owner 向量。"""

import importlib.util
import sqlite3
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
SCRIPT = ROOT / "scripts" / "build_embeddings.py"

spec = importlib.util.spec_from_file_location("build_embeddings_c61", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

BASE = "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"


def test_owner_rows_and_prune_vectors():
    con = sqlite3.connect(":memory:")
    con.execute(
        "CREATE TABLE memory_units (id TEXT PRIMARY KEY, at INTEGER, session TEXT,"
        " day TEXT, user_msg TEXT, reply TEXT)"
    )
    con.execute(
        "CREATE TABLE memory_vectors (unit_id TEXT PRIMARY KEY, dim INTEGER,"
        " vec BLOB, updated_at TEXT)"
    )
    con.executemany(
        "INSERT INTO memory_units VALUES (?,?,?,?,?,?)",
        [
            ("o", 1, BASE + "wechat:private:wxid_c5jpthmgpy6222", "2026-12-22",
             "主人", "回"),
            ("c", 2, BASE + "care:1", "2026-12-22", "care", "回"),
            ("a", 3, BASE + "ask_1", "2026-12-22", "ask", "回"),
        ],
    )
    con.executemany(
        "INSERT INTO memory_vectors VALUES (?,?,?,?)",
        [
            ("o", 2, b"", "t"),
            ("c", 2, b"", "t"),
            ("a", 2, b"", "t"),
            ("orphan", 2, b"", "t"),
        ],
    )
    assert [r[0] for r in mod.owner_rows(con)] == ["o"]
    assert mod.count_non_owner(con) == 3
    assert mod.prune_non_owner(con) == 3
    left = {r[0] for r in con.execute("SELECT unit_id FROM memory_vectors")}
    assert left == {"o"}
