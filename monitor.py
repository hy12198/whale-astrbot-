"""新家 72 小时监控：每 5 分钟记录一次存活和关键计数。

输出 D:\\whale-astrbot\\monitor.log，一行一次。
连续 2 次检测失败会写 ALERT.txt 并弹一个桌面提示。
"""

import sqlite3
import subprocess
import time
from pathlib import Path

import requests

LOG = Path(r"D:\whale-astrbot\monitor.log")
ALERT = Path(r"D:\whale-astrbot\ALERT.txt")
DIARY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)
INTERVAL = 300
_fail_streak = 0


def raise_alert(msg: str) -> None:
    """告警：写文件 + 桌面提示（不依赖微信，微信挂了也能看到）。"""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        ALERT.write_text(line + "\n", encoding="utf-8")
    except OSError:
        pass
    try:
        # Windows 自带的 msg 命令，能给当前会话弹提示；失败也不影响主循环
        subprocess.run(
            ["msg", "*", "/TIME:30", f"鲸鲸新家告警: {msg}"],
            capture_output=True,
            timeout=5,
        )
    except Exception:  # noqa: BLE001
        pass


def port_up(port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def bridge_up() -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        ).stdout
        return "python.exe" in out
    except Exception:  # noqa: BLE001
        return False


def counts() -> tuple[int, int]:
    try:
        con = sqlite3.connect(DIARY_DB)
        units = con.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0]
        diaries = con.execute("SELECT COUNT(*) FROM diary_entries").fetchone()[0]
        con.close()
        return units, diaries
    except Exception:  # noqa: BLE001
        return -1, -1


def relay_ok() -> bool:
    try:
        return requests.get("http://127.0.0.1:8787/healthz", timeout=3).status_code == 200
    except Exception:  # noqa: BLE001
        return False


def main() -> None:
    global _fail_streak
    while True:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        units, diaries = counts()
        r = relay_ok()
        a = port_up(6185)
        b = bridge_up()
        line = f"[{ts}] relay={r} astrbot={a} bridge={b} units={units} diaries={diaries}"
        print(line, flush=True)
        try:
            with LOG.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

        # 告警：连续 2 次（10 分钟）有服务不在就报
        if not (r and a):
            _fail_streak += 1
            if _fail_streak >= 2:
                down = [n for n, ok in (("relay", r), ("astrbot", a)) if not ok]
                raise_alert("服务不在：" + "、".join(down))
                _fail_streak = 0  # 报过就重置，避免每 5 分钟刷一次
        else:
            _fail_streak = 0
            try:
                if ALERT.exists():
                    ALERT.unlink()
            except OSError:
                pass
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
