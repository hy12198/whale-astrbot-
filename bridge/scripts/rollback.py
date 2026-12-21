"""回滚：停新桥接 → 重启旧桥接。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def main() -> int:
    import psutil

    for p in psutil.process_iter(["pid", "cmdline"]):
        cmd = " ".join(p.info.get("cmdline") or [])
        if "bridge" in cmd and "-m" in cmd.split() and "whale-bridge" in " ".join(p.info.get("cmdline") or []):
            try:
                subprocess.run(["taskkill", "/PID", str(p.info["pid"]), "/T", "/F"], capture_output=True)
                print(f"[OK] 新桥接已停 pid={p.info['pid']}")
            except Exception as exc:  # noqa: BLE001
                print(f"[!] 停新桥接失败：{exc!r}")

    subprocess.Popen(
        [r"D:\whale-girl\runtime\python\python.exe", "-u", r"examples\wechatauto_bridge.py"],
        cwd=r"D:\whale-girl",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    print("[OK] 旧桥接已重启")
    return 0


if __name__ == "__main__":
    sys.exit(main())
