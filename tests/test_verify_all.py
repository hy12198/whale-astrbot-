"""verify-all 的探测清理 / 动态日期 / 插件加载段 / 异常时清理（C-54）。"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(r"D:\whale-astrbot")


def _load():
    spec = importlib.util.spec_from_file_location("verify_all_under_test", ROOT / "verify-all.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _db(tmp_path):
    path = tmp_path / "memory.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE memory_units (at INTEGER, user_msg TEXT, session TEXT)")
    con.commit()
    con.close()
    return path


def test_date_ok_dynamic_months_and_days():
    mod = _load()
    jan = time.strptime("2027-01-05", "%Y-%m-%d")
    dec = time.strptime("2026-12-22", "%Y-%m-%d")
    assert mod._date_ok("今天是 1 月 5 号，星期二", jan)
    assert mod._date_ok("1月5日", jan)
    assert not mod._date_ok("12 月 13 号", jan)
    assert mod._date_ok("12月22号", dec)
    assert not mod._date_ok("12 月 13 号", dec)


def test_missing_plugins_only_checks_current_start_segment(tmp_path, monkeypatch):
    mod = _load()
    src = tmp_path / "plugins"
    (src / "p1").mkdir(parents=True)
    (src / "p2").mkdir()
    monkeypatch.setattr(mod, "PLUGIN_SRC", src)
    log = (
        "[old] Loading plugin p1 ...\n"
        "AstrBot started.\n"
        "Loading plugin p1 ...\n"
        "AstrBot started.\n"
    )
    assert mod._missing_plugins(log) == ["p2"]

    log2 = (
        "Loading plugin p1 ...\n"
        "Loading plugin p2 ...\n"
        "AstrBot started.\n"
    )
    assert mod._missing_plugins(log2) == []


def test_cleanup_removes_only_current_probe_rows(tmp_path, monkeypatch):
    mod = _load()
    db = _db(tmp_path)
    con = sqlite3.connect(db)
    con.execute(
        "INSERT INTO memory_units VALUES (?,?,?)",
        (1000, "你还记得我是谁吗", "old"),
    )
    con.execute(
        "INSERT INTO memory_units VALUES (?,?,?)",
        (int(time.time() * 1000), "你还记得我是谁吗", "probe"),
    )
    con.commit()
    con.close()
    monkeypatch.setattr(mod, "DB", db)
    start = int(time.time() * 1000) - 1000
    n = mod.cleanup(start, ["你还记得我是谁吗"])
    assert n == 1
    con = sqlite3.connect(db)
    rows = con.execute("SELECT user_msg, session FROM memory_units").fetchall()
    con.close()
    assert rows == [("你还记得我是谁吗", "old")]


def _fake_requests_get(url, **kw):
    if url.endswith("/healthz"):
        return SimpleNamespace(status_code=200, json=lambda: {"service": "whale-girl"})
    if url.endswith("/api/v1/openapi.json"):
        return SimpleNamespace(status_code=200, json=lambda: {})
    if url.endswith("/api/stickers/gate"):
        return SimpleNamespace(status_code=200, json=lambda: {"enabled": True})
    if url.endswith("/api/care/due"):
        return SimpleNamespace(status_code=200, json=lambda: {"due": False})
    return SimpleNamespace(status_code=200, json=lambda: {})


def _setup_main(tmp_path, monkeypatch, mod):
    db = _db(tmp_path)
    src = tmp_path / "plugins"
    (src / "p1").mkdir(parents=True)
    (src / "p2").mkdir()
    log = tmp_path / "astrbot.log"
    log.write_text(
        "[old] Loading plugin p1 ...\nAstrBot started.\n"
        "Loading plugin p1 ...\nLoading plugin p2 ...\nAstrBot started.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "DB", db)
    monkeypatch.setattr(mod, "LOCK", tmp_path / "acceptance.lock")
    monkeypatch.setattr(mod, "PLUGIN_SRC", src)
    monkeypatch.setattr(mod, "LOG_FILE", log)
    monkeypatch.setattr(mod, "REPORT", tmp_path / "verify-report.json")
    monkeypatch.setattr(mod.requests, "get", _fake_requests_get)
    return db


def test_main_cleans_probe_memory_and_lock(tmp_path, monkeypatch):
    mod = _load()
    db = _setup_main(tmp_path, monkeypatch, mod)
    t = time.localtime()
    today = f"{int(time.strftime('%m', t))}月{int(time.strftime('%d', t))}号"

    def fake_ask(msg, sid):
        con = sqlite3.connect(db)
        con.execute(
            "INSERT INTO memory_units VALUES (?,?,?)",
            (int(time.time() * 1000), msg, sid),
        )
        con.commit()
        con.close()
        if msg == mod.PROBE_QUESTIONS[0]:
            return "02 大肥鱼的哥"
        if msg == mod.PROBE_QUESTIONS[1]:
            return "每周两瓶"
        if msg == mod.PROBE_QUESTIONS[2]:
            return f"今天是 {today}，星期二"
        return "yyds 就是永远的神，网络流行语。"

    monkeypatch.setattr(mod, "ask", fake_ask)
    assert mod.main() == 0
    con = sqlite3.connect(db)
    rows = con.execute("SELECT user_msg FROM memory_units").fetchall()
    con.close()
    assert rows == []
    assert not (tmp_path / "acceptance.lock").exists()
    assert (tmp_path / "verify-report.json").exists()
    report = json.loads((tmp_path / "verify-report.json").read_text(encoding="utf-8"))
    assert any("插件加载" in r["name"] for r in report)


def test_main_cleans_up_when_ask_raises(tmp_path, monkeypatch):
    mod = _load()
    db = _setup_main(tmp_path, monkeypatch, mod)
    calls = []

    def fake_ask(msg, sid):
        calls.append(msg)
        con = sqlite3.connect(db)
        con.execute(
            "INSERT INTO memory_units VALUES (?,?,?)",
            (int(time.time() * 1000), msg, sid),
        )
        con.commit()
        con.close()
        if len(calls) == 2:
            raise RuntimeError("boom")
        return "02 大肥鱼的哥"

    monkeypatch.setattr(mod, "ask", fake_ask)
    with pytest.raises(RuntimeError, match="boom"):
        mod.main()
    con = sqlite3.connect(db)
    rows = con.execute("SELECT user_msg FROM memory_units").fetchall()
    con.close()
    assert rows == []
    assert not (tmp_path / "acceptance.lock").exists()
