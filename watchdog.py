"""桥接看门狗：桥接日志超过 N 分钟没动就自动重启它。

为什么需要：桥接今天卡了两次（日志停住 11 分钟，进程还活着但不处理消息），
每次都要人肉重启。这个脚本每 2 分钟检查一次日志 mtime，超时就杀掉重启。

用法（由计划任务每 2 分钟跑一次，或常驻）：
  D:\\whale-girl\\runtime\\python\\python.exe watchdog.py
"""

import subprocess
import sys
import time
from pathlib import Path

LOG = Path(r"D:\whale-girl\data\wechat-bridge-4x.log")
BRIDGE_PY = Path(r"D:\whale-girl\examples\wechatauto_bridge.py")
BRIDGE_PYTHON = Path(r"D:\whale-girl\runtime\python\python.exe")
STALL_SECONDS = 300  # 5 分钟没写日志就判定卡住
CHECK_INTERVAL = 120


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with Path(r"D:\whale-astrbot\watchdog.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def bridge_pids() -> list[int]:
    try:
        out = subprocess.run(
            [
                "wmic",
                "process",
                "where",
                "name='python.exe'",
                "get",
                "ProcessId,CommandLine",
                "/format:csv",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        ).stdout
    except Exception:  # noqa: BLE001
        return []
    pids = []
    for line in out.splitlines():
        if "wechatauto_bridge" in line:
            parts = [p.strip() for p in line.split(",") if p.strip()]
            for p in parts:
                if p.isdigit():
                    pids.append(int(p))
    return pids


def start_bridge() -> None:
    subprocess.Popen(
        [str(BRIDGE_PYTHON), "-u", str(BRIDGE_PY)],
        cwd=str(BRIDGE_PY.parent),
        creationflags=subprocess.CREATE_NO_WINDOW
        if hasattr(subprocess, "CREATE_NO_WINDOW")
        else 0,
    )


def main() -> int:
    if not LOG.exists():
        log("桥接日志不存在，跳过")
        return 0
    age = time.time() - LOG.stat().st_mtime
    pids = bridge_pids()

    if not pids:
        log("桥接进程不在，拉起")
        start_bridge()
        return 0

    if age > STALL_SECONDS:
        log(f"桥接日志 {int(age)}s 没动（> {STALL_SECONDS}s），判定卡住，重启 pid={pids}")
        for pid in pids:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True,
                timeout=20,
            )
        time.sleep(3)
        start_bridge()
        log("桥接已重启")
    else:
        log(f"桥接正常（日志 {int(age)}s 前更新，pid={pids}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
