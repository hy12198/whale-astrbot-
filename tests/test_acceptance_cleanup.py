"""C-50：验收探针脚本中途失败/中断时也要清掉已写入的测试记忆并释放锁。"""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute(
        """
        CREATE TABLE memory_units (
            id TEXT PRIMARY KEY, at INTEGER, session TEXT, day TEXT,
            user_msg TEXT, reply TEXT, faces TEXT, salience TEXT,
            total REAL, source TEXT
        )
        """
    )
    con.commit()
    con.close()


def _insert(path: Path, question: str) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "INSERT INTO memory_units (id, at, user_msg, reply) VALUES (?,?,?,?)",
        (uuid.uuid4().hex, int(time.time() * 1000) + 1, question, "ok"),
    )
    con.commit()
    con.close()


def _count(path: Path, question: str) -> int:
    con = sqlite3.connect(path)
    n = con.execute(
        "SELECT COUNT(*) FROM memory_units WHERE user_msg=?", (question,)
    ).fetchone()[0]
    con.close()
    return n


def test_ask_her_cleans_up_when_probe_raises(tmp_path, monkeypatch):
    mod = _load("ask_her_under_test", "ask_her.py")
    db = tmp_path / "memory.db"
    _make_db(db)
    lock = tmp_path / "acceptance.lock"
    monkeypatch.setattr(mod, "DB", db)
    monkeypatch.setattr(mod, "LOCK", lock)
    calls = {"n": 0}

    def fake_ask(text, timeout=180):
        calls["n"] += 1
        _insert(db, text)
        if calls["n"] == 2:
            raise RuntimeError("network down")
        return "ok"

    monkeypatch.setattr(mod, "ask", fake_ask)
    with pytest.raises(RuntimeError):
        mod.main(["问题X", "--times", "2"])
    assert calls["n"] == 2
    assert _count(db, "问题X") == 0
    assert not lock.exists()


def test_memory_acceptance_cleans_up_when_probe_raises(tmp_path, monkeypatch):
    mod = _load("memory_acceptance_under_test", "memory_acceptance.py")
    db = tmp_path / "memory.db"
    _make_db(db)
    lock = tmp_path / "acceptance.lock"
    monkeypatch.setattr(mod, "DB", db)
    monkeypatch.setattr(mod, "LOCK", lock)
    monkeypatch.setattr(
        mod,
        "CASES",
        [
            (1, "题一", ("OK",), "e"),
            (2, "题二", ("OK",), "e"),
        ],
    )

    def fake_ask(text, timeout=180):
        if text == "题二":
            raise RuntimeError("boom")
        _insert(db, text)
        return "OK"

    monkeypatch.setattr(mod, "ask", fake_ask)
    with pytest.raises(RuntimeError):
        mod.main(["--quiet"])
    assert _count(db, "题一") == 0
    assert not lock.exists()
