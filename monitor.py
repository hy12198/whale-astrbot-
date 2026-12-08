"""新家 72 小时监控：每 5 分钟记录一次存活和关键计数。

输出 D:\\whale-astrbot\\monitor.log，一行一次。
"""

import sqlite3
import time
from pathlib import Path

import requests

LOG = Path(r"D:\whale-astrbot\monitor.log")
DIARY_DB = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_diary\data\memory.db"
)
INTERVAL = 300


def port_up(port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def bridge_up() -> bool:
    import subprocess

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
    while True:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        units, diaries = counts()
        line = (
            f"[{ts}] relay={relay_ok()} astrbot={port_up(6185)} "
            f"bridge={bridge_up()} units={units} diaries={diaries}"
        )
        print(line, flush=True)
        try:
            with LOG.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
