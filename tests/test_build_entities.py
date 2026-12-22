"""C-60：实体表只从主人私聊的 memory_units 构建，并支持清空重建。"""

import importlib.util
import sqlite3
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
SCRIPT = ROOT / "scripts" / "build_entities.py"

spec = importlib.util.spec_from_file_location("build_entities_c60", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

BASE = "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"


def _db():
    con = sqlite3.connect(":memory:")
    con.execute(
        "CREATE TABLE memory_units (id INTEGER, at INTEGER, session TEXT,"
        " day TEXT, user_msg TEXT, reply TEXT)"
    )
    return con


def test_build_entities_owner_only_and_rebuild():
    con = _db()
    con.executemany(
        "INSERT INTO memory_units VALUES (?,?,?,?,?,?)",
        [
            (1, 1, BASE + "wechat:private:wxid_c5jpthmgpy6222", "2026-12-22",
             "主人和鲸鲸聊 deepseek", ""),
            (2, 2, BASE + "care:1", "2026-12-22",
             "主人和鲸鲸 care deepseek", ""),
            (3, 3, BASE + "ask_1", "2026-12-22",
             "主人和鲸鲸 ask deepseek", ""),
            (4, 4, BASE + "wechat:private:perf_test", "2026-12-22",
             "主人和鲸鲸 test deepseek", ""),
        ],
    )
    out = mod.build(con, mod.KNOWN, rebuild=True)
    assert out["units"] == 1
    mentions = dict(con.execute("SELECT name, mentions FROM entities").fetchall())
    assert mentions == {"02": 1, "鲸鲸": 1, "deepseek": 1}
    evidence_ids = {r[0] for r in con.execute("SELECT evidence_unit_id FROM relations")}
    assert evidence_ids == {1}
    # rebuild 会清掉旧的实体/关系
    con.execute(
        "INSERT INTO entities(name, aliases, kind, mentions) VALUES('stale','','x',99)"
    )
    con.execute(
        "INSERT INTO relations(src, dst, kind, evidence_unit_id, ts) "
        "VALUES('stale','02','co_occurs',1,'x')"
    )
    con.commit()
    mod.build(con, mod.KNOWN, rebuild=True)
    names = {r[0] for r in con.execute("SELECT name FROM entities")}
    assert "stale" not in names
