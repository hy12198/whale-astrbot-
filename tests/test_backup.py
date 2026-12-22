"""备份脚本的「失败不毁旧备份 / 非零退出 / 成功才清理」（C-54）。"""

from __future__ import annotations

import importlib.util
import sqlite3
import time
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
SCRIPT = ROOT / "backup.py"


def _load():
    spec = importlib.util.spec_from_file_location("backup_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _prep(tmp_path, monkeypatch, mod):
    archive = tmp_path / "backup" / "daily"
    archive.mkdir(parents=True)
    monkeypatch.setattr(mod, "ARCHIVE", archive)
    monkeypatch.setattr(mod, "ALERT", tmp_path / "ALERT.txt")
    db = tmp_path / "data_v4.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t(x)")
    con.commit()
    con.close()
    src_dir = tmp_path / "state"
    src_dir.mkdir()
    (src_dir / "s.txt").write_text("ok", encoding="utf-8")
    cfg = tmp_path / "cmd_config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mod, "DB_FILES", [db])
    monkeypatch.setattr(mod, "COPY_DIRS", [(src_dir, "state")])
    monkeypatch.setattr(mod, "SINGLE_FILES", [(cfg, "cmd_config.json")])
    monkeypatch.setattr(mod, "PLUGIN_DATA_ROOT", tmp_path / "plugins")
    return archive, db, cfg


def test_success_writes_backup_and_cleans_old(tmp_path, monkeypatch):
    mod = _load()
    archive, db, cfg = _prep(tmp_path, monkeypatch, mod)
    old = archive / "20200101"
    old.mkdir()
    (old / "junk.txt").write_text("old", encoding="utf-8")

    assert mod.main() == 0
    target = archive / time.strftime("%Y%m%d")
    assert (target / db.name).is_file()
    assert (target / "state" / "s.txt").is_file()
    assert (target / "cmd_config.json").is_file()
    assert not old.exists()
    assert not (tmp_path / "ALERT.txt").exists()


def test_failure_preserves_old_backups_and_exits_nonzero(tmp_path, monkeypatch):
    mod = _load()
    archive, _db, _cfg = _prep(tmp_path, monkeypatch, mod)
    monkeypatch.setattr(mod, "DB_FILES", [tmp_path / "missing.db"])
    old = archive / "20200101"
    old.mkdir()
    (old / "keep.txt").write_text("good old backup", encoding="utf-8")

    assert mod.main() == 1
    assert (old / "keep.txt").read_text(encoding="utf-8") == "good old backup"
    assert not (archive / time.strftime("%Y%m%d")).exists()
    assert not (archive / f"{time.strftime('%Y%m%d')}.tmp").exists()
    txt = (tmp_path / "ALERT.txt").read_text(encoding="utf-8")
    assert "每日备份失败" in txt


def test_alert_appends_instead_of_clobbering_other_sources(tmp_path, monkeypatch):
    """C-54：ALERT.txt 共用，备份失败只能追加，不能盖掉 monitor/git 的告警。"""
    mod = _load()
    _prep(tmp_path, monkeypatch, mod)
    alert = tmp_path / "ALERT.txt"
    alert.write_text(
        "[2026-12-22 03:00:00] 每日 git 备份失败：push 失败\n", encoding="utf-8"
    )
    monkeypatch.setattr(mod, "DB_FILES", [tmp_path / "missing.db"])

    assert mod.main() == 1
    txt = alert.read_text(encoding="utf-8")
    assert "每日 git 备份失败" in txt
    assert "每日备份失败" in txt
