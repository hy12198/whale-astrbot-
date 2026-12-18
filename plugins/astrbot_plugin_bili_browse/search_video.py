#!/usr/bin/env python3
"""调用旧家 B 站 MCP 引擎做关键词搜索，给 AstrBot 返回 JSON（C-5）。"""
import asyncio
import json
import sys
from pathlib import Path

home = Path(sys.argv[1]).resolve()
keyword = str(sys.argv[2]).strip()
num = int(sys.argv[3]) if len(sys.argv) > 3 else 5
sys.path.insert(0, str(home))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

try:
    import mcp_server  # noqa: E402

    async def main():
        raw = await mcp_server.bili_search(keyword, num=num)
        data = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(data, dict):
            data = {"ok": True, **data}
        print(json.dumps(data, ensure_ascii=False))

    asyncio.run(main())
except Exception as error:
    print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
    raise SystemExit(1)
