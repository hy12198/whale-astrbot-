"""问她一句话，把回复打出来。可以同一句连问 N 次看稳不稳定。

用途（H-2「回答稳定性」的验收工具）：同一题连问三次，看是不是每次都答得出。
    python scripts/ask_her.py "我们约过什么事？" --times 3 --expect 两瓶,咖啡

不带 --expect 就只打印回复。跑完会把她这几次说的话从 memory_units 里删掉，
免得「测试题」变成她以后翻到的旧事。
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import time
from pathlib import Path

import requests

ROOT = Path(r"D:\whale-astrbot")
DB = ROOT / "AstrBot" / "data" / "plugins" / "astrbot_plugin_whale_diary" / "data" / "memory.db"
API = "http://127.0.0.1:6185/api/v1/chat"
MASTER = "wxid_c5jpthmgpy6222"
# 探测句不许进她的草稿（否则变成「她的一天」里的一次来访）
LOCK = ROOT / "state" / "acceptance.lock"


def _key() -> str:
    return (ROOT / ".api-key").read_text(encoding="utf-8").strip()


def ask(text: str, timeout: int = 180) -> str:
    body = {
        "username": MASTER,
        "session_id": f"ask_{int(time.time())}_{random.randint(1, 99999)}",
        "message": text,
        "enable_streaming": True,
    }
    parts: list[str] = []
    with requests.post(
        API,
        headers={
            "Authorization": f"Bearer {_key()}",
            "Content-Type": "application/json",
        },
        json=body,
        stream=True,
        timeout=(10, timeout),
    ) as r:
        r.raise_for_status()
        for raw in r.iter_lines(decode_unicode=True):
            if not raw or not raw.startswith("data:"):
                continue
            try:
                ev = json.loads(raw[5:].strip())
            except Exception:  # noqa: BLE001
                continue
            if ev.get("type") == "plain" and ev.get("chain_type") not in (
                "reasoning",
                "tool_call",
                "tool_call_result",
            ):
                data = ev.get("data")
                if isinstance(data, str):
                    parts.append(data)
    return "".join(parts).strip()


def cleanup(start_ms: int, questions: list[str]) -> int:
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--times", type=int, default=1)
    ap.add_argument("--expect", default="", help="逗号分隔的关键词，命中任一算答出")
    args = ap.parse_args(argv)

    expects = [w.strip() for w in args.expect.split(",") if w.strip()]
    start_ms = int(time.time() * 1000)
    hits = 0
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(f"ask_her {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
    cleaned = 0
    try:
        for i in range(1, max(1, args.times) + 1):
            reply = ask(args.question)
            ok = any(k in reply for k in expects) if expects else None
            if ok:
                hits += 1
            mark = "" if ok is None else ("PASS" if ok else "FAIL")
            print(f"--- 第 {i} 次 {mark}".rstrip())
            print(reply[:400])
            print()
    finally:
        # 超时/网络错误/Ctrl+C 时也要清掉已经写进 memory_units 的探测问答，
        # 并保证先清理再删锁（锁在，别的流程不会挤进来）。
        try:
            cleaned = cleanup(start_ms, [args.question])
        finally:
            LOCK.unlink(missing_ok=True)
    if expects:
        print(f"=== 命中 {hits}/{max(1, args.times)}（关键词 {'/'.join(expects)}）===")
    print(f"（已删掉这 {max(1, args.times)} 次问话留下的记忆 {cleaned} 条）")
    return 0 if (not expects or hits == max(1, args.times)) else 1


if __name__ == "__main__":
    sys.exit(main())
