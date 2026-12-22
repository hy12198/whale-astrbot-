"""新家全量验收：逐项跑，输出通过/失败 + 证据。

C-54（audit-ops）：探测问话会写进长期记忆，跑完必须清掉（并且期间放
acceptance.lock，别让深醒把探测句写进草稿）；日期断言不再写死 12 月/13 号；
插件加载只看本次启动段，并按真实插件数报告。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

import requests

ROOT = Path(r"D:\whale-astrbot")
BASE = "http://127.0.0.1:6185"
RELAY = "http://127.0.0.1:8787"
MASTER = "wxid_c5jpthmgpy6222"
KEY_FILE = ROOT / ".api-key"
DB = (
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_diary"
    / "data"
    / "memory.db"
)
LOCK = ROOT / "state" / "acceptance.lock"
PLUGIN_SRC = ROOT / "plugins"
LOG_FILE = ROOT / "AstrBot" / "data" / "logs" / "astrbot.log"
REPORT = ROOT / "verify-report.json"
PROBE_QUESTIONS = [
    "你还记得我是谁吗",
    "我一周喝几次咖啡？",
    "今天几号？星期几？",
    "yyds 是什么梗",
]

results: list[tuple[str, bool, str]] = []


def _key() -> str:
    return KEY_FILE.read_text(encoding="utf-8").strip()


def check(name: str, ok: bool, evidence: str) -> None:
    results.append((name, ok, evidence))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {evidence}")


def ask(msg: str, sid: str) -> str:
    body = {
        "username": MASTER,
        "session_id": sid,
        "message": msg,
        "enable_streaming": True,
    }
    try:
        with requests.post(
            f"{BASE}/api/v1/chat",
            headers={
                "Authorization": f"Bearer {_key()}",
                "Content-Type": "application/json",
            },
            json=body,
            stream=True,
            timeout=(10, 180),
        ) as r:
            reply = []
            for raw in r.iter_lines(decode_unicode=True):
                if not raw or not raw.startswith("data:"):
                    continue
                p = raw[5:].strip()
                if not p:
                    continue
                try:
                    ev = json.loads(p)
                except json.JSONDecodeError:
                    continue
                if ev.get("type") == "plain" and ev.get("chain_type") not in (
                    "reasoning",
                    "tool_call",
                    "tool_call_result",
                ):
                    d = ev.get("data")
                    if isinstance(d, str):
                        reply.append(d)
        return "".join(reply)
    except Exception as exc:  # noqa: BLE001
        return f"__ERR__{exc}"


def cleanup(start_ms: int, questions: list[str]) -> int:
    """删掉本次验收问话在 memory_units 里留下的行（成功/异常都调用）。"""
    try:
        con = sqlite3.connect(DB)
        marks = ",".join("?" * len(questions))
        cur = con.execute(
            f"DELETE FROM memory_units WHERE at>=? AND user_msg IN ({marks})",
            (start_ms, *questions),
        )
        con.commit()
        n = cur.rowcount
        con.close()
        return n
    except Exception:  # noqa: BLE001
        return -1


def _date_ok(reply: str, now: time.struct_time | None = None) -> bool:
    t = now or time.localtime()
    month = int(time.strftime("%m", t))
    day = int(time.strftime("%d", t))
    return bool(
        re.search(rf"(?<!\d){month}\s*月", reply)
        and re.search(rf"(?<!\d){day}\s*[日号]", reply)
    )


def _expected_plugins() -> list[str]:
    if not PLUGIN_SRC.is_dir():
        return []
    return sorted(p.name for p in PLUGIN_SRC.iterdir() if p.is_dir())


def _plugin_load_block(log_text: str) -> str:
    """取「最近一次启动」对应的 Loading plugin 段。

    AstrBot 每次启动先打印 Loading plugin，再打印 AstrBot started.；
    所以本次加载段位于上一个 AstrBot started. 之后、最后一个之前。
    """
    marker = "AstrBot started."
    ends = [m.start() for m in re.finditer(re.escape(marker), log_text)]
    if not ends:
        return ""
    start = ends[-2] if len(ends) >= 2 else 0
    return log_text[start : ends[-1]]


def _missing_plugins(log_text: str) -> list[str]:
    block = _plugin_load_block(log_text)
    return [n for n in _expected_plugins() if f"Loading plugin {n} " not in block]


def main() -> int:
    results.clear()
    # 1. 服务健康
    try:
        h = requests.get(f"{RELAY}/healthz", timeout=5).json()
        check("relay 健康", h.get("service") == "whale-girl", str(h))
    except Exception as exc:  # noqa: BLE001
        check("relay 健康", False, str(exc))

    try:
        r = requests.get(f"{BASE}/api/v1/openapi.json", timeout=5)
        check("AstrBot OpenAPI", r.status_code == 200, f"HTTP {r.status_code}")
    except Exception as exc:  # noqa: BLE001
        check("AstrBot OpenAPI", False, str(exc))

    ts = int(time.time())
    start_ms = int(time.time() * 1000)
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(f"verify-all {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
    cleaned = 0
    try:
        # 2. 记忆：人物卡
        reply = ask(PROBE_QUESTIONS[0], f"v_mem_{ts}")
        check("人物卡记忆", "02" in reply, reply[:80])

        # 3. 星汐长期档案
        reply = ask(PROBE_QUESTIONS[1], f"v_xingxi_{ts}")
        ok = any(k in reply for k in ("两瓶", "两次", "一周2", "11", "一天一瓶", "每天一瓶"))
        check("星汐长期档案", ok, reply[:120])

        # 4. 时间锚点
        reply = ask(PROBE_QUESTIONS[2], f"v_time_{ts}")
        check("时间锚点", _date_ok(reply), reply[:80])

        # 5. 梗百科
        reply = ask(PROBE_QUESTIONS[3], f"v_meme_{ts}")
        check("梗百科", len(reply) > 10, reply[:80])
    finally:
        # 探测期间放在锁里：whale_alive 看到锁就不把探测句写进草稿；
        # 先清理记忆再删锁（和 ask_her 同一纪律）。
        try:
            cleaned = cleanup(start_ms, PROBE_QUESTIONS)
        finally:
            LOCK.unlink(missing_ok=True)

    # 6. 情绪状态
    try:
        st = json.loads(
            Path(
                r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json"
            ).read_text(encoding="utf-8-sig")
        )
        check(
            "情绪状态机",
            len(st.get("history") or []) > 0,
            f"baseline={st.get('baseline')} history={len(st.get('history') or [])}",
        )
    except Exception as exc:  # noqa: BLE001
        check("情绪状态机", False, str(exc))

    # 7. 表情包 gate
    try:
        g = requests.get(f"{RELAY}/api/stickers/gate", timeout=5).json()
        check("表情包 gate", g.get("enabled") is True, str(g)[:100])
    except Exception as exc:  # noqa: BLE001
        check("表情包 gate", False, str(exc))

    # 8. care due
    try:
        d = requests.get(
            f"{RELAY}/api/care/due", params={"last": 0, "sentToday": 0}, timeout=5
        ).json()
        check("主动搭话判定", "due" in d, str(d)[:120])
    except Exception as exc:  # noqa: BLE001
        check("主动搭话判定", False, str(exc))

    # 9. 插件加载（只看本次启动段）
    try:
        log = LOG_FILE.read_text(encoding="utf-8", errors="replace")
        expected = _expected_plugins()
        missing = _missing_plugins(log)
        name = f"{len(expected)} 个插件加载"
        check(name, not missing, f"缺 {missing}" if missing else "全部加载")
    except Exception as exc:  # noqa: BLE001
        check(f"{len(_expected_plugins())} 个插件加载", False, str(exc))

    # 10. 循环保护
    try:
        cfg = json.loads(
            Path(r"D:\whale-astrbot\AstrBot\data\cmd_config.json").read_text(
                encoding="utf-8-sig"
            )
        )
        ms = cfg.get("agent", {}).get("config", {}).get("misc", {}).get("max_steps")
        # 2026-12-12 P1-4：工具轮 46s 偏慢，max_steps 从 16 收到 6（普通聊天 5.5s）
        check("工具循环保护", int(ms or 0) >= 6, f"max_steps={ms}")
    except Exception as exc:  # noqa: BLE001
        check("工具循环保护", False, str(exc))

    # 汇总
    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    print(f"\n=== 验收汇总：{passed}/{total} 通过 ===")
    for name, ok, ev in results:
        if not ok:
            print(f"FAILED: {name} -> {ev}")
    print(f"（本次探测问话已从长期记忆清理 {cleaned} 条）")

    REPORT.write_text(
        json.dumps(
            [{"name": n, "ok": o, "evidence": e} for n, o, e in results],
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
