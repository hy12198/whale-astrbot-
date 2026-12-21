"""Shadow 比对：新桥接只读扫一轮，输出「它会分派哪些消息」，不调用 relay。

用法：
  D:\\whale-astrbot\\python\\python.exe scripts\\shadow_compare.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, r"D:\whale-astrbot\python\Lib\site-packages")

WINDOW_MIN = 10  # 只看最近 10 分钟


def main() -> int:
    from bridge.database.reader import WeChatDBReader
    from wechatauto import WeChatDB

    db = WeChatDB()
    reader = WeChatDBReader(db)
    now = time.time()
    rows = []
    for chat in reader.sessions(limit=30):
        if not chat.id:
            continue
        msgs = reader.messages(chat.id, limit=20)
        for m in msgs:
            if now - (m.created_at or 0) <= WINDOW_MIN * 60:
                rows.append(
                    {
                        "chat": chat.name or chat.id,
                        "chat_id": chat.id,
                        "kind": m.kind.value,
                        "text": (m.text or "")[:60],
                        "seq": m.seq,
                        "sender": m.sender_id,
                    }
                )
    rows.sort(key=lambda r: r["seq"])
    print(f"最近 {WINDOW_MIN} 分钟消息 {len(rows)} 条：")
    for r in rows:
        print(f"  [{r['chat']}] {r['kind']} {r['text']!r} seq={r['seq']}")

    out = Path(__file__).resolve().parents[1] / "state" / "shadow_last.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n已写入 {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
