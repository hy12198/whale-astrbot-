"""C-54 sync_plugins：目标残留、孤儿插件、显式 --prune、--check/--only 非零、失败回滚。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")


def _load():
    spec = importlib.util.spec_from_file_location(
        "sync_plugins_under_test", ROOT / "scripts" / "sync_plugins.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _setup(tmp_path, monkeypatch):
    mod = _load()
    src = tmp_path / "plugins"
    dst = tmp_path / "AstrBot" / "data" / "plugins"
    src.mkdir(parents=True)
    dst.mkdir(parents=True)
    monkeypatch.setattr(mod, "SRC", src)
    monkeypatch.setattr(mod, "DST", dst)
    monkeypatch.setattr(mod, "BACKUP_ROOT", tmp_path / "backups")
    return mod, src, dst


def _put(base: Path, rel: str, text: str) -> None:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _sample_plan(mod, src: Path, dst: Path) -> None:
    # p1：目标有旧内容和源已删除的 stale.py，另有运行时数据不应被动
    _put(src, "p1/main.py", "v2")
    _put(src, "p1/new.py", "n")
    _put(dst, "p1/main.py", "v1")
    _put(dst, "p1/stale.py", "stale")
    _put(dst, "p1/data/keep.json", "keep")
    _put(dst, "p1/memory.db", "db")
    # p2：目标独有的整个插件（孤儿）
    _put(dst, "p2/main.py", "orphan")
    _put(dst, "p2/data/state.json", "state")
    # p3：只在新源里
    _put(src, "p3/main.py", "new")


def test_plan_sees_target_leftovers_and_orphans(tmp_path, monkeypatch):
    mod, src, dst = _setup(tmp_path, monkeypatch)
    _sample_plan(mod, src, dst)

    rows = {r["name"]: r for r in mod.plan()}
    assert rows["p1"]["action"] == "update"
    assert rows["p1"]["changed"] == ["main.py", "new.py"]
    assert rows["p1"]["stale"] == ["stale.py"]  # data/keep.json 和 memory.db 被跳过
    assert rows["p2"]["action"] == "orphan"
    assert rows["p2"]["stale"] == ["main.py"]
    assert rows["p3"]["action"] == "new"
    assert rows["p3"]["changed"] == ["main.py"]


def test_check_reports_residue_without_writing_and_unknown_only_fails(
    tmp_path, monkeypatch, capsys
):
    mod, src, dst = _setup(tmp_path, monkeypatch)
    _sample_plan(mod, src, dst)
    before = (dst / "p1" / "main.py").read_bytes()
    before_stale = (dst / "p1" / "stale.py").read_bytes()

    assert mod.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert "orphan" in out and "目标残留" in out
    assert (dst / "p1" / "main.py").read_bytes() == before
    assert (dst / "p1" / "stale.py").read_bytes() == before_stale

    assert mod.main(["--only", "NOPE"]) == 2


def test_prune_removes_stale_code_but_keeps_runtime_data(tmp_path, monkeypatch):
    mod, src, dst = _setup(tmp_path, monkeypatch)
    _sample_plan(mod, src, dst)

    # 默认同步只复制；残留没删，返回非零，不能假报成功
    assert mod.main([]) == 1
    assert (dst / "p1" / "main.py").read_text(encoding="utf-8") == "v2"
    assert (dst / "p1" / "new.py").is_file()
    assert (dst / "p1" / "stale.py").is_file()
    assert (dst / "p2" / "main.py").is_file()

    # --prune 才删残留/孤儿代码；运行时数据保留
    assert mod.main(["--prune"]) == 0
    assert not (dst / "p1" / "stale.py").exists()
    assert not (dst / "p2" / "main.py").exists()
    assert (dst / "p1" / "data" / "keep.json").read_text(encoding="utf-8") == "keep"
    assert (dst / "p2" / "data" / "state.json").read_text(encoding="utf-8") == "state"
    assert (dst / "p1" / "memory.db").exists()
    assert mod.main(["--check"]) == 0
    assert list(mod.BACKUP_ROOT.rglob("stale.py"))


def test_copy_failure_rolls_back_all_written_files(tmp_path, monkeypatch, capsys):
    mod, src, dst = _setup(tmp_path, monkeypatch)
    _put(src, "p1/a.py", "new-a")
    _put(src, "p1/b.py", "new-b")
    _put(dst, "p1/a.py", "old-a")
    _put(dst, "p1/b.py", "old-b")

    real = mod._copy_over
    state = {"failed": False}

    def flaky(s, t):
        if t.name == "b.py" and t.parent == dst / "p1" and not state["failed"]:
            state["failed"] = True
            raise OSError("disk full")
        return real(s, t)

    monkeypatch.setattr(mod, "_copy_over", flaky)
    assert mod.main([]) == 1
    assert "已回滚" in capsys.readouterr().out
    assert (dst / "p1" / "a.py").read_text(encoding="utf-8") == "old-a"
    assert (dst / "p1" / "b.py").read_text(encoding="utf-8") == "old-b"
    assert not list((dst / "p1").glob("*.sync-tmp"))
