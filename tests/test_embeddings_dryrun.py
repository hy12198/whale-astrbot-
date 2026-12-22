"""M-1c：向量预计算脚本 `build_embeddings.py` 的离线边界（2026-12-13 新逻辑）。

这个脚本会调智谱 embedding 接口，所以测试只碰**不联网的路径**：
  - DDL 建表（memory_vectors）
  - `--dry-run` 绝不写表、绝不发请求
  - 增量：已有向量的 unit 不再算
  - `--limit` 截断
  - 单批网络失败不崩（打印后继续）
  - 向量写入是 float32 BLOB（维度可还原）

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m pytest tests/test_embeddings_dryrun.py -q
"""

import importlib.util
import sqlite3
from pathlib import Path

import pytest

SCRIPT = Path(r"D:\whale-astrbot\scripts\build_embeddings.py")


def load_script():
    spec = importlib.util.spec_from_file_location("build_embeddings_t", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


be = load_script()


@pytest.fixture
def db(tmp_path, monkeypatch):
    p = tmp_path / "memory.db"
    con = sqlite3.connect(p)
    con.executescript(
        """
        CREATE TABLE memory_units (
          id TEXT PRIMARY KEY, at INTEGER, session TEXT, day TEXT,
          user_msg TEXT, reply TEXT
        );
        """
    )
    owner = (
        "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"
        "wechat:private:wxid_c5jpthmgpy6222"
    )
    con.executemany(
        "INSERT INTO memory_units(id, at, session, day, user_msg, reply) VALUES(?,?,?,?,?,?)",
        [
            ("u1", 1, owner, "2026-12-14", "我今天加班了", "累坏了吧"),
            ("u2", 2, owner, "2026-12-14", "咖啡喝了两瓶", "记下了"),
        ],
    )
    con.commit()
    con.close()
    monkeypatch.setattr(be, "DB", p)
    return p


def tables(p):
    con = sqlite3.connect(p)
    try:
        return [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
    finally:
        con.close()


class TestDryRun:
    def test_creates_table_but_writes_nothing(self, db, monkeypatch):
        called = []
        monkeypatch.setattr(be, "embed", lambda texts: called.append(texts) or [])
        rc = be.main(["--dry-run"])
        assert rc == 0
        assert "memory_vectors" in tables(db)
        assert called == [], "dry-run 不许发 embedding 请求"
        con = sqlite3.connect(db)
        assert con.execute("select count(*) from memory_vectors").fetchone()[0] == 0
        con.close()

    def test_limit_zero_means_all(self, db):
        rc = be.main(["--dry-run", "--limit", "0"])
        assert rc == 0

    def test_limit_slices_todo(self, db, monkeypatch):
        seen = []
        monkeypatch.setattr(be, "embed", lambda texts: seen.append(texts) or [[0.0] * 4 for _ in texts])
        monkeypatch.setattr(be, "BACKUP", db.parent / "backup")
        be.main(["--limit", "1"])
        assert len(seen) == 1
        assert len(seen[0]) == 1, "limit=1 只应处理一条"


class TestIncremental:
    def test_existing_vectors_are_skipped(self, db, monkeypatch):
        con = sqlite3.connect(db)
        con.executescript(be.DDL)
        con.execute(
            "INSERT INTO memory_vectors(unit_id, dim, vec, updated_at) VALUES('u1',4,?, 'x')",
            (b"\x00" * 16,),
        )
        con.commit()
        con.close()

        seen = []
        monkeypatch.setattr(be, "embed", lambda texts: seen.append(texts) or [[1.0, 2.0, 3.0, 4.0] for _ in texts])
        monkeypatch.setattr(be, "BACKUP", db.parent / "backup")
        be.main([])
        assert len(seen) == 1
        assert "咖啡喝了两瓶" in seen[0][0], "只算没算过的那条"
        assert all("加班" not in t for t in seen[0])

    def test_rebuild_recomputes_all(self, db, monkeypatch):
        con = sqlite3.connect(db)
        con.executescript(be.DDL)
        con.execute(
            "INSERT INTO memory_vectors(unit_id, dim, vec, updated_at) VALUES('u1',4,?, 'x')",
            (b"\x00" * 16,),
        )
        con.commit()
        con.close()

        seen = []
        monkeypatch.setattr(be, "embed", lambda texts: seen.append(texts) or [[1.0, 2.0, 3.0, 4.0] for _ in texts])
        monkeypatch.setattr(be, "BACKUP", db.parent / "backup")
        be.main(["--rebuild"])
        assert len(seen[0]) == 2, "--rebuild 要重算全部"


class TestFailures:
    def test_batch_failure_does_not_crash(self, db, monkeypatch):
        def boom(texts):
            raise RuntimeError("HTTP 500")

        monkeypatch.setattr(be, "embed", boom)
        monkeypatch.setattr(be, "BACKUP", db.parent / "backup")
        rc = be.main([])
        assert rc == 0, "单批失败不能让脚本退出码非 0"
        con = sqlite3.connect(db)
        assert con.execute("select count(*) from memory_vectors").fetchone()[0] == 0
        con.close()

    def test_vector_is_float32_blob(self, db, monkeypatch):
        import numpy as np

        monkeypatch.setattr(be, "embed", lambda texts: [[0.5, 1.5, 2.5] for _ in texts])
        monkeypatch.setattr(be, "BACKUP", db.parent / "backup")
        be.main([])
        con = sqlite3.connect(db)
        row = con.execute("select dim, vec from memory_vectors limit 1").fetchone()
        con.close()
        assert row is not None
        dim, blob = row
        assert dim == 3
        arr = np.frombuffer(blob, dtype=np.float32)
        assert arr.tolist() == [0.5, 1.5, 2.5]
