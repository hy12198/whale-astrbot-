"""真正切换：停旧桥接 → 新桥接 full 模式常驻。

用法：
  D:\\whale-astrbot\\python\\python.exe scripts/switch_now.py

回滚：
  D:\\whale-astrbot\\python\\python.exe scripts/rollback.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = r"D:\whale-astrbot\python\python.exe"
OLD_BRIDGE = r"D:\whale-girl\runtime\python\python.exe"
OLD_WORKDIR = r"D:\whale-girl"


def _old_pids() -> list[int]:
    import psutil

    out = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        if "wechatauto_bridge" in " ".join(p.info.get("cmdline") or []):
            out.append(p.info["pid"])
    return out


def main() -> int:
    sys.path.insert(0, str(ROOT))
    print("=== 切换到新桥接 ===")

    for pid in _old_pids():
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        print(f"[OK] 旧桥接已停 pid={pid}")
    time.sleep(2)

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    log_out = open(ROOT / "state" / "new-stdout.log", "a", encoding="utf-8")
    log_err = open(ROOT / "state" / "new-stderr.log", "a", encoding="utf-8")
    proc = subprocess.Popen(
        [PY, "-m", "bridge", "--config", str(ROOT / "config.toml"), "--mode", "full"],
        cwd=str(ROOT),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=env,
        stdout=log_out,
        stderr=log_err,
    )
    print(f"[OK] 新桥接已启动 pid={proc.pid}（full 模式，常驻）")
    time.sleep(10)
    if proc.poll() is not None:
        print(f"[X] 新桥接 10 秒内退出 exit={proc.returncode}，请跑 rollback.py")
        return 2
    print("[OK] 新桥接运行中")
    print("\n现在发一条微信消息测试。回滚用 scripts/rollback.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
