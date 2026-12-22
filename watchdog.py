"""全链路看门狗：桥接卡住自动重启；AstrBot / relay 挂了自动拉起。

检查顺序（每 2 分钟）：
  1. 6185（AstrBot）没监听 → 拉起
  2. 8787（relay）没监听   → 拉起（本轮跳过桥接判死：心跳是 relay 写的）
  3. 桥接进程不在          → 拉起（带 --mode full）
  4. 桥接心跳 300s 没更新  → 杀掉重启（日志静默不再单独判死）

用法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe D:\\whale-astrbot\\watchdog.py
"""

import socket
import subprocess
import sys
import time
from pathlib import Path
import json

# G-2（2026-12-21）：桥接代码已并入 D:\whale-astrbot\bridge（GitHub 仓库）；
# D:\whale-bridge 留作兼容 junction，旧路径仍可用。
LOG = Path(r"D:\whale-astrbot\bridge\state\new-stderr.log")
HB_PATH = Path(r"D:\whale-astrbot\bridge-heartbeat.json")
BRIDGE_PY = Path(r"D:\whale-astrbot\bridge")
BRIDGE_PYTHON = Path(r"D:\whale-astrbot\python\python.exe")
# --mode full 必须显式带上：config.toml 万一被改回 shadow，watchdog 拉起的就是
# 只读桥接——消息进库、一句话不回，而且日志一切正常，排查半天。
BRIDGE_ARGS = [
    "-m",
    "bridge",
    "--config",
    r"D:\whale-astrbot\bridge\config.toml",
    "--mode",
    "full",
]
VENV_PYTHON = Path(r"D:\whale-astrbot\venv\Scripts\python.exe")
ASTRBOT_DIR = Path(r"D:\whale-astrbot\AstrBot")
RELAY_DIR = Path(r"D:\whale-astrbot")
# 桥接每 20s 上报一次心跳，心跳文件由 relay 落盘。
HB_FRESH_S = 120  # 120s 内有心跳 = 活着
HB_STALL_S = 300  # 300s 无心跳 = 死（15 次上报全丢）
STALL_SECONDS = 600  # 仅当心跳文件缺失时，退回日志兜底
FAIL_EVIDENCE_MIN = 10  # 日志里的「心跳上报失败」只认最近 10 分钟
HEARTBEAT_FAIL_MARK = "心跳上报失败"


def _read_heartbeat() -> tuple[float | None, object]:
    """读 relay 落盘的桥接心跳，返回 (多久之前, listener)。读不到返回 (None, None)。"""
    try:
        data = json.loads(HB_PATH.read_text(encoding="utf-8"))
        at = int(data.get("at") or 0)
        if not at:
            return None, None
        return time.time() - at / 1000, data.get("listener")
    except (OSError, ValueError, TypeError):
        return None, None


def _recent_fail_lines(minutes: int) -> list[str]:
    """最近 N 分钟内的「心跳上报失败」行。

    以前是扫全文件——一条历史失败记录会变成永久罪证，之后每次日志静默都被判死。
    """
    cutoff = time.time() - minutes * 60
    out: list[str] = []
    try:
        with LOG.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if HEARTBEAT_FAIL_MARK not in line:
                    continue
                try:
                    ts = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
                except ValueError:
                    continue
                if ts >= cutoff:
                    out.append(line[:40])
    except OSError:
        pass
    return out[-3:]


def _bridge_stuck(age: float) -> tuple[bool, str]:
    """桥接是否真卡住。

    主判据是心跳：桥接每 20s 上报，relay 落盘，还带 listener（监听线程是否活着）。
    日志只作兜底——新桥接 INFO 日志本来就少，空闲时不写是常态，拿它判死会误杀。
    """
    hb_age, listener = _read_heartbeat()

    if hb_age is not None:
        if hb_age < HB_FRESH_S:
            if listener is False:
                return True, f"心跳新鲜但 listener=False（监听线程死了，{int(hb_age)}s 前）"
            return False, f"心跳正常（{int(hb_age)}s 前，listener={listener}）"
        if hb_age < HB_STALL_S:
            return False, f"心跳 {int(hb_age)}s 前（偏旧，未到 {HB_STALL_S}s）"
        fails = _recent_fail_lines(FAIL_EVIDENCE_MIN)
        why = f"心跳 {int(hb_age)}s 没更新（> {HB_STALL_S}s）"
        if fails:
            why += f"，最近 {FAIL_EVIDENCE_MIN} 分钟上报失败 {len(fails)} 次"
        return True, why

    # 心跳文件都没有：退回日志兜底，失败证据必须限时
    if age <= STALL_SECONDS:
        return False, ""
    fails = _recent_fail_lines(FAIL_EVIDENCE_MIN)
    if fails:
        return True, f"无心跳文件 + 日志 {int(age)}s 没动 + 最近失败 {len(fails)} 次"
    return False, f"无心跳文件，日志 {int(age)}s 没动（可能只是空闲）"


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
        if "-m bridge" in line or "whale-bridge" in line:
            parts = [p.strip() for p in line.split(",") if p.strip()]
            for p in parts:
                if p.isdigit():
                    pids.append(int(p))
    return pids


def astrbot_pids() -> list[int]:
    """在跑/正在启动的 AstrBot main.py 进程。

    2026-12-21 15:56 开机：start-all.ps1 先拉起 AstrBot（要十几秒才监听 6185），
    watchdog 这一轮看到 6185 还没开、又拉起一个 → 双实例 + 端口 6185 冲突
    （新实例 `2026-12-21 15:56:44.902` 报「端口已被占用」）。
    拉起前先看进程在不在，避免和 start-all 抢。
    """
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
        low = line.lower()
        if "main.py" not in low or "whale-astrbot" not in low:
            continue
        if "monitor" in low or "relay" in low or "bridge" in low:
            continue
        parts = [p.strip() for p in line.split(",") if p.strip()]
        for p in parts:
            if p.isdigit():
                pids.append(int(p))
    return pids


def ensure_astrbot() -> str:
    """AstrBot 一轮检查，返回日志行（不自己写日志，便于测试）。"""
    if port_up(6185):
        return "AstrBot 正常"
    live = astrbot_pids()
    if live:
        return f"AstrBot 正在启动（pid={live}），跳过拉起"
    spawn(VENV_PYTHON, ["main.py"], ASTRBOT_DIR, "astrbot-stderr.log")
    return "AstrBot 6185 没监听，拉起"


LOGS = Path(r"D:\whale-astrbot\logs")


def spawn(
    exe: Path, args: list[str], cwd: Path, stderr_name: str | None = None
) -> None:
    """拉起子进程；stderr 落盘，崩溃/端口冲突时才有据可查。

    两个坑都在这里：
    1. 不接 stderr（stderr=None）时子进程会**继承父进程的 stderr**——watchdog 前台
       跑时，管道被长命子进程占着不关，父进程就跑不完（monitor.py 挂住同源）。
    2. 桥接以前没传 stderr_name，日志全进继承的管道，等于全丢——所以
       new-stderr.log 永远只有两行。
    所以默认用 DEVNULL，绝不继承；要日志就显式给路径（支持绝对路径）。
    """
    stderr = subprocess.DEVNULL
    if stderr_name:
        target = Path(stderr_name)
        if not target.is_absolute():
            target = LOGS / target
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            stderr = open(target, "a", encoding="utf-8", errors="replace")
        except OSError:
            stderr = subprocess.DEVNULL
    try:
        subprocess.Popen(
            [str(exe), *args],
            cwd=str(cwd),
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            creationflags=subprocess.CREATE_NO_WINDOW
            if hasattr(subprocess, "CREATE_NO_WINDOW")
            else 0,
        )
    finally:
        if stderr is not subprocess.DEVNULL:
            stderr.close()


def _check_bridge_zstd() -> None:
    """桥接解释器缺 zstandard 时告警（微信 4.x 长文本会静默变成占位符）。

    以前这个检查根本不存在：包缺了，vendor 静默降级成 "[文本]"，
    三层日志都是「成功」，只有主人眼睛能看出她答非所问。
    """
    try:
        proc = subprocess.run(
            [str(BRIDGE_PYTHON), "-c", "import zstandard"],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"桥接依赖自检跑不动：{exc!r}")
        return
    if proc.returncode != 0:
        msg = (
            f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 桥接解释器缺 zstandard："
            f"微信 4.x 的长文本会读成 [文本]（约 30% 消息被吞）。"
            f"修法：{BRIDGE_PYTHON} -m pip install zstandard 然后重启桥接"
        )
        log(msg)
        try:
            # C-54：ALERT.txt 多来源共用，追加写；不要覆盖别的告警。
            with Path(r"D:\whale-astrbot\ALERT.txt").open("a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except OSError:
            pass


def main() -> int:
    _check_bridge_zstd()
    # 1. AstrBot（先看进程再拉起，别和 start-all.ps1 抢，见 astrbot_pids）
    log(ensure_astrbot())

    # 2. relay
    relay_restarted = False
    if not port_up(8787):
        log("relay 8787 没监听，拉起")
        spawn(VENV_PYTHON, ["whale-relay.py"], RELAY_DIR, "relay-stderr.log")
        relay_restarted = True
    else:
        log("relay 正常")

    # 3. 桥接进程 + 4. 心跳/日志卡死
    if not LOG.exists():
        log("桥接日志不存在，跳过桥接检查")
        return 0
    age = time.time() - LOG.stat().st_mtime
    pids = bridge_pids()

    if not pids:
        log("桥接进程不在，拉起")
        spawn(BRIDGE_PYTHON, BRIDGE_ARGS, BRIDGE_PY, str(LOG))
        return 0

    if relay_restarted:
        # 心跳文件是 relay 落盘的：relay 刚拉起时心跳必然是旧值，
        # 这一轮判死会白白误杀一个活着的桥接。下一轮再看。
        log("relay 刚拉起，本轮跳过桥接卡死判定")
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
        spawn(BRIDGE_PYTHON, BRIDGE_ARGS, BRIDGE_PY, str(LOG))
        log("桥接已重启")
    else:
        log(f"桥接正常（{why or f'日志 {int(age)}s 前更新'}，pid={pids}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
