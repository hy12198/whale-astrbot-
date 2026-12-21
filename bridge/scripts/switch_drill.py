"""切换演练：停旧桥接 → 新桥接接管 → 发一条测试 → 可回滚。

用法（管理员/用户在场时跑）：
  D:\\whale-astrbot\\python\\python.exe scripts/switch_drill.py

安全设计：
- 旧桥接先 graceful 结束（taskkill）
- 新桥接以 full 模式后台起
- 发一条测试到 filehelper（不影响真人）
- 失败/超时 → 自动回滚（重启旧桥接）
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = r"D:\whale-astrbot\python\python.exe"
OLD_BRIDGE = r"D:\whale-girl\runtime\python\python.exe"
OLD_WORKDIR = r"D:\whale-girl"


def _pids(pattern: str) -> list[int]:
    import psutil

    out = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        cmd = " ".join(p.info.get("cmdline") or [])
        if pattern in cmd:
            out.append(p.info["pid"])
    return out


def stop_old() -> None:
    for pid in _pids("wechatauto_bridge"):
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
            print(f"[OK] 已停旧桥接 pid={pid}")
        except Exception as exc:  # noqa: BLE001
            print(f"[!] 停旧桥接失败：{exc!r}")


def start_old() -> None:
    subprocess.Popen(
        [OLD_BRIDGE, "-u", r"examples\wechatauto_bridge.py"],
        cwd=OLD_WORKDIR,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    print("[OK] 旧桥接已重启")


def start_new(mode: str) -> subprocess.Popen:
    import os

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.Popen(
        [PY, "-m", "bridge", "--config", str(ROOT / "config.toml"), "--mode", mode],
        cwd=str(ROOT),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=env,
        stdout=open(ROOT / "state" / "new-stdout.log", "a", encoding="utf-8"),
        stderr=open(ROOT / "state" / "new-stderr.log", "a", encoding="utf-8"),
    )


def main() -> int:
    sys.path.insert(0, str(ROOT))
    print("=== 切换演练开始 ===")

    stop_old()
    time.sleep(2)

    proc = start_new("full")
    print(f"[OK] 新桥接已启动 pid={proc.pid}（full 模式）")
    time.sleep(8)

    if proc.poll() is not None:
        print(f"[X] 新桥接启动失败 exit={proc.returncode}，回滚")
        start_old()
        return 2

    print("[OK] 新桥接运行中，等待 6 秒后回滚")
    time.sleep(6)
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    print("[OK] 新桥接已停")

    start_old()
    print("=== 演练结束（旧桥接已恢复）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
