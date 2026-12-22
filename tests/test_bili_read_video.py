"""C-53：read_video 自己 detached 起 ASR，`.running` 不再被 asyncio 收尾删掉。"""

import asyncio
import importlib.util
import os
import subprocess
import sys
import time
import types
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_bili_browse" / "read_video.py"

FAKE_ASR = """\
import pathlib, sys, time
bv = sys.argv[1]
out = sys.argv[sys.argv.index("-o") + 1]
time.sleep(1.0)
pathlib.Path(out).write_text("这是转写出的字幕文字", encoding="utf-8")
"""


def _pid_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes

            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def _load(tmp_path, monkeypatch, bv="BV1test"):
    home = tmp_path / "home"
    (home / "tmp").mkdir(parents=True)
    script = home / "asr.py"
    script.write_text(FAKE_ASR, encoding="utf-8")
    mod = types.ModuleType("mcp_server")
    mod.DUTY_HOME = home
    mod._pid_alive = _pid_alive
    mod._transcribe_paths = lambda b: (
        sys.executable,
        script,
        home / "tmp" / (b + ".txt"),
    )
    monkeypatch.setitem(sys.modules, "mcp_server", mod)
    monkeypatch.setattr(sys, "argv", ["read_video.py", str(home), bv])
    spec = importlib.util.spec_from_file_location("read_video_under_test", PLUGIN)
    rv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rv)
    return rv, home, script


def test_asr_started_once_and_running_survives(tmp_path, monkeypatch):
    rv, home, _ = _load(tmp_path, monkeypatch)
    calls = []
    real_popen = subprocess.Popen

    def counting(*a, **k):
        calls.append(a[0])
        return real_popen(*a, **k)

    monkeypatch.setattr(rv.subprocess, "Popen", counting)
    r1 = asyncio.run(rv.transcript_of("BV1test"))
    assert r1["ok"] and r1["state"] == "running"
    running = home / "tmp" / "BV1test.running"
    assert running.exists()
    assert int(running.read_text(encoding="utf-8").strip()) != os.getpid()

    # 第二次读：ASR 还在跑 ⇒ 只返回 running，不再起第二份
    r2 = asyncio.run(rv.transcript_of("BV1test"))
    assert r2["state"] == "running"
    assert len(calls) == 1

    # 等子进程写完 .txt，第三次读直接拿结果
    out = home / "tmp" / "BV1test.txt"
    deadline = time.time() + 10
    while time.time() < deadline and not out.exists():
        time.sleep(0.1)
    assert out.exists(), "fake ASR 没跑完"
    r3 = asyncio.run(rv.transcript_of("BV1test"))
    assert r3["state"] == "done" and "字幕" in r3["text"]


def test_stale_running_file_with_dead_pid_is_replaced(tmp_path, monkeypatch):
    rv, home, _ = _load(tmp_path, monkeypatch)
    running = home / "tmp" / "BV1test.running"
    running.write_text("999999", encoding="utf-8")
    r = asyncio.run(rv.transcript_of("BV1test"))
    assert r["state"] == "running"
    new_pid = int(running.read_text(encoding="utf-8").strip())
    assert new_pid != 999999
    assert new_pid > 0
