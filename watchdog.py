"""全链路看门狗：桥接卡住自动重启；AstrBot / relay 挂了自动拉起。

检查顺序（每 2 分钟）：
  1. 6185（AstrBot）没监听 → 拉起
  2. 8787（relay）没监听   → 拉起
  3. 桥接进程不在          → 拉起
  4. 桥接日志 5 分钟没动   → 杀掉重启

用法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe D:\\whale-astrbot\\watchdog.py
"""

import socket
import subprocess
import sys
import time
from pathlib import Path
import json

LOG = Path(r"D:\whale-girl\data\wechat-bridge-4x.log")
BRIDGE_PY = Path(r"D:\whale-girl\examples\wechatauto_bridge.py")
BRIDGE_PYTHON = Path(r"D:\whale-girl\runtime\python\python.exe")
VENV_PYTHON = Path(r"D:\whale-astrbot\venv\Scripts\python.exe")
ASTRBOT_DIR = Path(r"D:\whale-astrbot\AstrBot")
RELAY_DIR = Path(r"D:\whale-astrbot")
STALL_SECONDS = 600  # 桥接日志 10 分钟没动才怀疑（空闲时本来就不写日志）
HEARTBEAT_FAIL_MARK = "心跳上报失败"


def _bridge_stuck(age: float) -> tuple[bool, str]:
    """桥接是否真卡住。

    现在有更好的证据：relay 会记录桥接心跳（bridge-heartbeat.json），
    里面带 listener（监听线程是否活着）。听 listener 比猜日志可靠得多。
    """
    hb = Path(r"D:\whale-astrbot\bridge-heartbeat.json")
    try:
        data = json.loads(hb.read_text(encoding="utf-8"))
        hb_age = time.time() - int(data.get("at") or 0) / 1000
        listener = data.get("listener")
        if hb_age < 120:
            if listener is False:
                return True, f"心跳正常但 listener=False（监听线程死了，{int(hb_age)}s 前）"
            return False, f"心跳正常（{int(hb_age)}s 前，listener={listener}）"
        # 心跳也旧了，才看日志 + 心跳失败
    except (OSError, ValueError):
        pass

    if age <= STALL_SECONDS:
        return False, ""
    try:
        recent = []
        with LOG.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if HEARTBEAT_FAIL_MARK in line:
                    recent.append(line[:40])
        tail = recent[-3:]
    except OSError:
        tail = []
    if tail:
        return True, f"日志 {int(age)}s 没动 + 最近心跳失败 {len(tail)} 次"
    return False, f"日志 {int(age)}s 没动，但无心跳失败（可能只是空闲）"


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with Path(r"D:\whale-astrbot\watchdog.log").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def port_up(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) == 0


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


def spawn(exe: Path, args: list[str], cwd: Path) -> None:
    subprocess.Popen(
        [str(exe), *args],
        cwd=str(cwd),
        creationflags=subprocess.CREATE_NO_WINDOW
        if hasattr(subprocess, "CREATE_NO_WINDOW")
        else 0,
    )


def main() -> int:
    # 1. AstrBot
    if not port_up(6185):
        log("AstrBot 6185 没监听，拉起")
        spawn(VENV_PYTHON, ["main.py"], ASTRBOT_DIR)
    else:
        log("AstrBot 正常")

    # 2. relay
    if not port_up(8787):
        log("relay 8787 没监听，拉起")
        spawn(VENV_PYTHON, ["whale-relay.py"], RELAY_DIR)
    else:
        log("relay 正常")

    # 3. 桥接进程 + 4. 日志卡死
    if not LOG.exists():
        log("桥接日志不存在，跳过桥接检查")
        return 0
    age = time.time() - LOG.stat().st_mtime
    pids = bridge_pids()

    if not pids:
        log("桥接进程不在，拉起")
        spawn(BRIDGE_PYTHON, ["-u", str(BRIDGE_PY)], BRIDGE_PY.parent)
        return 0

    stuck, why = _bridge_stuck(age)
    if stuck:
        log(f"桥接卡住（{why}），重启 pid={pids}")
        for pid in pids:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True,
                timeout=20,
            )
        time.sleep(3)
        spawn(BRIDGE_PYTHON, ["-u", str(BRIDGE_PY)], BRIDGE_PY.parent)
        log("桥接已重启")
    else:
        log(f"桥接正常（{why or f'日志 {int(age)}s 前更新'}，pid={pids}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
