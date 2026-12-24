#!/usr/bin/env python3
"""取 B站 视频封面，交给本机视觉模型描述。

用法：
    python cover_view.py <bili-duty-home> <bvid>

只描述封面本身（人物/场景/构图/大标题）；不代表看过视频正文。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

COVER_PROMPT = (
    "这是B站视频的封面。用2-3句话描述画面里能看到什么（人物/场景/构图/大标题文字），"
    "以及它给人的第一印象。不要评价视频内容质量，不要编造画面里没有的东西。"
)


def _out(value: dict) -> None:
    sys.stdout.write(json.dumps(value, ensure_ascii=False) + "\n")


def _describe_cover(image_b64: str, mime: str) -> str:
    payload = json.dumps(
        {"image": image_b64, "mime": mime, "prompt": COVER_PROMPT}
    ).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:8787/api/vision",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if body.get("reason") == "no_vision_provider":
            return ""
        return str(body.get("text") or "").strip()
    except Exception:
        return ""


async def _main(home: Path, bvid: str) -> dict:
    sys.path.insert(0, str(home))
    os.environ["BILI_MCP_TOOLS"] = "bili_cover"
    import mcp_server  # noqa: PLC0415

    items = await mcp_server.bili_cover(bvid)
    meta: dict = {}
    image_b64 = ""
    mime = "image/jpeg"
    for item in items or []:
        kind = getattr(item, "type", "")
        if kind == "text":
            try:
                data = json.loads(getattr(item, "text", "") or "{}")
            except Exception:
                data = {}
            if isinstance(data, dict):
                meta = data
        elif kind == "image":
            image_b64 = str(getattr(item, "data", "") or "")
            mime = str(getattr(item, "mimeType", "") or "image/jpeg")
    if not meta.get("ok"):
        return {"ok": False, "error": str(meta.get("error") or "取封面失败")[:300]}
    if not image_b64:
        return {"ok": False, "error": "B站返回了封面信息，但没有图片。"}
    desc = _describe_cover(image_b64, mime)
    if not desc:
        return {
            "ok": False,
            "bvid": bvid,
            "title": meta.get("title") or "",
            "error": "封面取到了，但本机视觉模型没有给出描述（可能未配置）。",
        }
    return {
        "ok": True,
        "bvid": bvid,
        "title": meta.get("title") or "",
        "duration": meta.get("duration"),
        "cover_kb": meta.get("cover_kb"),
        "description": desc[:1500],
    }


def main() -> None:
    if len(sys.argv) < 3:
        _out({"ok": False, "error": "参数不足"})
        return
    try:
        _out(asyncio.run(_main(Path(sys.argv[1]).resolve(), str(sys.argv[2]).strip())))
    except Exception as exc:  # noqa: BLE001
        _out({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]})


if __name__ == "__main__":
    main()
