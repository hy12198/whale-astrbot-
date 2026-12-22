"""G-1：每日 git 备份的补推逻辑（2026-12-14 补）。

背景：以前的 `main()` 在「暂存区没改动」时直接 return——**上次推送失败留下的
本地提交永远不会被补推**（今天 `43d911a` 就被网络卡在本地两小时）。现在
不管有没有新提交，只要本地领先 `origin/main` 就推。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
SCRIPT = ROOT / "scripts" / "git_backup.py"


def _load():
    spec = importlib.util.spec_from_file_location("git_backup_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _prep(tmp_path, monkeypatch, mod):
    git = tmp_path / "git.exe"
    git.write_text("", encoding="utf-8")
    monkeypatch.setattr(mod, "GIT", git)
    monkeypatch.setattr(mod, "LOG", tmp_path / "log.txt")
    monkeypatch.setattr(mod, "ALERT", tmp_path / "ALERT.txt")
    return git


def test_no_new_changes_but_ahead_still_pushes(tmp_path, monkeypatch):
    mod = _load()
    _prep(tmp_path, monkeypatch, mod)
    calls = []

    def fake(*args, timeout=300):
        calls.append(args)
        if args == ("add", "-A"):
            return 0, ""
        if args == ("diff", "--cached", "--quiet"):
            return 0, ""
        if args[0] == "fetch":
            return 0, ""
        if args == ("rev-list", "--count", "origin/main..HEAD"):
            return 0, "2"
        if args[0] == "push":
            return 0, "ok"
        return 0, ""

    monkeypatch.setattr(mod, "_git", fake)
    assert mod.main() == 0
    assert ("push", "origin", "HEAD:main") in calls
    assert not (tmp_path / "ALERT.txt").exists()


def test_no_changes_and_not_ahead_skips_push(tmp_path, monkeypatch):
    mod = _load()
    _prep(tmp_path, monkeypatch, mod)
    calls = []

    def fake(*args, timeout=300):
        calls.append(args)
        if args == ("diff", "--cached", "--quiet"):
            return 0, ""
        if args[0] == "fetch":
            return 0, ""
        if args[0] == "rev-list":
            return 0, "0"
        return 0, ""

    monkeypatch.setattr(mod, "_git", fake)
    assert mod.main() == 0
    assert not any(c and c[0] == "push" for c in calls)


def test_new_changes_are_committed_and_pushed(tmp_path, monkeypatch):
    mod = _load()
    _prep(tmp_path, monkeypatch, mod)
    calls = []

    def fake(*args, timeout=300):
        calls.append(args)
        if args == ("diff", "--cached", "--quiet"):
            return 1, ""  # 有改动
        if args and args[0] == "-c":
            return 0, ""
        if args[0] == "fetch":
            return 0, ""
        if args[0] == "rev-list":
            return 0, "1"
        if args[0] == "push":
            return 0, "ok"
        return 0, ""

    monkeypatch.setattr(mod, "_git", fake)
    assert mod.main() == 0
    assert any(c and c[0] == "-c" and "commit" in c for c in calls)
    assert any(c and c[0] == "push" for c in calls)


def test_push_failure_writes_alert(tmp_path, monkeypatch):
    mod = _load()
    _prep(tmp_path, monkeypatch, mod)

    def fake(*args, timeout=300):
        if args == ("diff", "--cached", "--quiet"):
            return 0, ""
        if args[0] == "fetch":
            return 0, ""
        if args[0] == "rev-list":
            return 0, "1"
        if "push" in args:
            return 1, "fatal: could not access github"
        return 0, ""

    monkeypatch.setattr(mod, "_git", fake)
    assert mod.main() == 1
    txt = (tmp_path / "ALERT.txt").read_text(encoding="utf-8")
    assert "push 失败" in txt


def test_push_falls_back_to_curlopt_resolve_when_dns_fails(tmp_path, monkeypatch):
    """C-53：github.com DNS 被污染时，push 失败后用 curloptResolve 重试成功。"""
    mod = _load()
    _prep(tmp_path, monkeypatch, mod)
    calls = []

    def fake(*args, timeout=300):
        calls.append(args)
        if args == ("diff", "--cached", "--quiet"):
            return 0, ""
        if args and args[0] == "fetch":
            return 0, ""
        if args[0] == "rev-list":
            return 0, "1"
        if "push" in args:
            if "http.curloptResolve=github.com:443:140.82.112.3" in args:
                return 0, "ok"
            return 1, "fatal: Failed to connect to github.com"
        return 0, ""

    monkeypatch.setattr(mod, "_git", fake)
    assert mod.main() == 0
    assert any(
        "http.curloptResolve=github.com:443:140.82.112.3" in c and "push" in c
        for c in calls
    )
    assert not (tmp_path / "ALERT.txt").exists()
    log = (tmp_path / "log.txt").read_text(encoding="utf-8")
    assert "curloptResolve=140.82.112.3" in log


def test_fetch_falls_back_to_curlopt_resolve_when_dns_fails(tmp_path, monkeypatch):
    mod = _load()
    _prep(tmp_path, monkeypatch, mod)
    calls = []

    def fake(*args, timeout=300):
        calls.append(args)
        if args == ("diff", "--cached", "--quiet"):
            return 0, ""
        if "fetch" in args:
            if "http.curloptResolve=github.com:443:140.82.113.3" in args:
                return 0, ""
            return 1, "fatal: Failed to connect to github.com"
        if args[0] == "rev-list":
            return 0, "1"
        if "push" in args:
            return 0, "ok"
        return 0, ""

    monkeypatch.setattr(mod, "_git", fake)
    assert mod.main() == 0
    assert any(
        "http.curloptResolve=github.com:443:140.82.113.3" in c and "fetch" in c
        for c in calls
    )
    assert not (tmp_path / "ALERT.txt").exists()
