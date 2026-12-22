"""新家 72 小时监控：每 5 分钟记录一次存活和关键计数。

输出 D:\\whale-astrbot\\monitor.log，一行一次。
连续 2 次检测失败会写 ALERT.txt 并弹一个桌面提示。
"""

import json
import re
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
ASTRBOT_LOG = Path(r"D:\whale-astrbot\AstrBot\data\logs\astrbot.log")
INTERVAL = 300
_fail_streak = 0
_balance_alerted = False


OWN_ALERT_TAG = "[monitor]"
BALANCE_ALERT_TAG = "[monitor-balance]"
BALANCE_WINDOW_MIN = 10


def _append_alert(tag: str, msg: str) -> None:
    """告警：写文件 + 桌面提示（不依赖微信，微信挂了也能看到）。"""
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {tag} {msg}"
    try:
        with ALERT.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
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


def raise_alert(msg: str) -> None:
    """服务/消息类告警。C-54：ALERT.txt 是多个来源共用的，只追加不覆盖。"""
    _append_alert(OWN_ALERT_TAG, msg)


def raise_balance_alert(msg: str) -> None:
    """模型账户余额类告警，用独立标记，避免被服务恢复清掉。"""
    _append_alert(BALANCE_ALERT_TAG, msg)


def _clear_alert(tag: str) -> None:
    try:
        text = ALERT.read_text(encoding="utf-8")
    except OSError:
        return
    lines = text.splitlines()
    kept = [ln for ln in lines if tag not in ln]
    if len(kept) == len(lines):
        return
    try:
        if kept:
            ALERT.write_text("\n".join(kept) + "\n", encoding="utf-8")
        else:
            ALERT.unlink()
    except OSError:
        pass


def clear_own_alert() -> None:
    """服务恢复时只移除 monitor 自己写的行，其它来源的告警保留。"""
    _clear_alert(OWN_ALERT_TAG)


def clear_balance_alert() -> None:
    _clear_alert(BALANCE_ALERT_TAG)


def recent_balance_error(
    now: float | None = None, window_min: int = BALANCE_WINDOW_MIN
) -> str:
    """AstrBot 日志最近 window_min 分钟里有没有 402 余额不足。"""
    try:
        raw = ASTRBOT_LOG.read_bytes()
    except OSError:
        return ""
    # 只看尾部，避免每 5 分钟读完整份大日志。
    if len(raw) > 8_000_000:
        raw = raw[-8_000_000:]
    text = raw.decode("utf-8", errors="replace")
    cutoff = (time.time() if now is None else float(now)) - window_min * 60
    for line in reversed(text.splitlines()):
        if "Insufficient Balance" not in line and "Error code: 402" not in line:
            continue
        m = re.match(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})", line)
        if not m:
            continue
        try:
            ts = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        if ts >= cutoff:
            return line.strip()
    return ""


def port_up(port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) == 0


BRIDGE_HB = Path(r"D:\whale-astrbot\bridge-heartbeat.json")


def bridge_up() -> bool:
    """桥接是否真的在收发：优先看 relay 记下的心跳（含 listener）。

    以前用 `tasklist` 找 python.exe——relay、monitor 自己都叫 python.exe，
    桥接死了也会判 True（假绿灯）。心跳里 listener 才是"监听线程还活着"。
    """
    try:
        data = json.loads(BRIDGE_HB.read_text(encoding="utf-8"))
        age = time.time() - int(data.get("at") or 0) / 1000
        if age < 120:
            return data.get("listener") is not False
    except (OSError, ValueError):
        pass
    # 心跳缺失/过期才回落进程名，且必须认新家桥接（-m bridge / whale-astrbot\bridge / 兼容 junction whale-bridge）
    # 不能用旧家 wechatauto_bridge：两套桥接并存时会误判成「桥接还活着」。
    try:
        out = subprocess.run(
            [
                "wmic",
                "process",
                "where",
                "name='python.exe'",
                "get",
                "CommandLine",
                "/format:csv",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        ).stdout
        return (
            ("-m bridge" in out)
            or ("whale-astrbot\\bridge" in out)
            or ("whale-bridge" in out)
        )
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


RELAY_LOG = Path(r"D:\whale-astrbot\relay.log")


def failure_stats() -> tuple[int, int]:
    """今天收到了几条、失败了几条。

    服务活着不代表能用：今天就有 8 次「转述失败」，用户看到的是「她不回」。
    只看 relay=True 会漏掉这种情况。
    """
    recv = fail = 0
    today = time.strftime("%Y-%m-%d")
    try:
        with RELAY_LOG.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.startswith(f"[{today}"):
                    continue
                if "收到 [" in line:
                    recv += 1
                elif "转述失败" in line and "（连接类" not in line and "（内容类" not in line:
                    # 只算最终失败；"（连接类 n/4）"是重试中间态，别让失败率虚高
                    fail += 1
    except OSError:
        return -1, -1
    return recv, fail


def down_units(relay_ok: bool, astrbot_ok: bool, bridge_ok: bool) -> list[str]:
    """哪些服务不在（D5：以前只看 relay/astrbot，bridge 挂了不告警）。"""
    return [
        name
        for name, ok in (
            ("relay", relay_ok),
            ("astrbot", astrbot_ok),
            ("bridge", bridge_ok),
        )
        if not ok
    ]


def main() -> None:
    global _fail_streak, _balance_alerted
    while True:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        if recent_balance_error():
            if not _balance_alerted:
                raise_balance_alert("模型账户余额不足：鲸鲸可能回不了话，请检查 DeepSeek 余额")
                _balance_alerted = True
        else:
            _balance_alerted = False
            clear_balance_alert()
        units, diaries = counts()
        r = relay_ok()
        a = port_up(6185)
        b = bridge_up()
        recv, fail = failure_stats()
        line = (
            f"[{ts}] relay={r} astrbot={a} bridge={b} "
            f"units={units} diaries={diaries} recv={recv} fail={fail}"
        )
        print(line, flush=True)
        try:
            with LOG.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

        # 告警：连续 2 次（10 分钟）有服务不在就报
        if not (r and a and b):
            _fail_streak += 1
            if _fail_streak >= 2:
                raise_alert("服务不在：" + "、".join(down_units(r, a, b)))
                _fail_streak = 0  # 报过就重置，避免每 5 分钟刷一次
        else:
            _fail_streak = 0
            clear_own_alert()
        # 消息失败率告警：今天失败 >= 3 条 且 失败率 >= 15%
        if recv > 0 and fail >= 3 and fail / max(recv, 1) >= 0.15:
            raise_alert(f"消息失败偏多：今天失败 {fail}/{recv} 条（{fail*100//recv}%）")
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
