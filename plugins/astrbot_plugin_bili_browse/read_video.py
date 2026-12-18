#!/usr/bin/env python3
"""调用参考插件的 B 站 MCP 引擎，输出一个 JSON 给桥接插件。

2026-12-06 加：bili_frames（故事板裁帧）+ /api/vision 描述，
让鲸鲸能"看到画面"而不只是读字幕和评论。
"""
import asyncio
import json
import os
import sys
import urllib.request
from pathlib import Path

home = Path(sys.argv[1]).resolve()
bvid = str(sys.argv[2]).strip()
sys.path.insert(0, str(home))
# 输出固定 UTF-8：否则中文在 GBK 控制台下会写坏，插件那边 JSON 解析会失败
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
# bili_frames / bili_cover 以前没进白名单，所以「看画面」一直是关着的
os.environ.setdefault("BILI_MCP_TOOLS", "bili_video_info,bili_subtitle,bili_comments,bili_frames")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

import mcp_server  # noqa: E402


def parse(value, fallback):
    try:
        return json.loads(value)
    except Exception:
        return fallback


def kernel_port():
    try:
        f = Path(__file__).resolve().parents[2] / "data" / "server-port.txt"
        value = int(f.read_text(encoding="utf-8").strip())
        return value if 0 < value < 65536 else 8787
    except Exception:
        return 8787


def describe_frame(image_b64):
    payload = json.dumps({
        "image": image_b64,
        "mime": "image/jpeg",
        "prompt": "这是 B 站视频里的一帧。用一句话说画面里是什么（人物/场景/在做什么/有没有大字幕），不要评价，不要编。",
    }).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:%d/api/vision" % kernel_port(),
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return str(body.get("text") or "") if body.get("ok") else ""
    except Exception:
        return ""


async def frames_of(target):
    """取故事板帧 + 让视觉模型描述前两帧。失败不影响字幕/评论。"""
    try:
        items = await mcp_server.bili_frames(target, 3)
    except Exception as error:
        return {"ok": False, "error": str(error)[:200]}

    meta = {}
    images = []
    for item in items or []:
        kind = getattr(item, "type", "")
        if kind == "text":
            meta = parse(getattr(item, "text", ""), {})
        elif kind == "image":
            images.append(getattr(item, "data", ""))

    descriptions = []
    for b64 in images[:2]:
        text = describe_frame(b64)
        if text:
            descriptions.append(text)
    return {
        "ok": True,
        "count": len(images),
        "covered_sec": meta.get("covered_sec"),
        "descriptions": descriptions,
    }


async def main():
    info = await mcp_server.bili_video_info(bvid)
    subtitle = await mcp_server.bili_subtitle(bvid)
    comments = await mcp_server.bili_comments(bvid, 8)
    frames = await frames_of(bvid)
    print(json.dumps({
        "ok": True,
        "bvid": bvid,
        "info": parse(info, {"raw": info}),
        "subtitle": parse(subtitle, {"text": subtitle}),
        "comments": parse(comments, {"comments": []}),
        "frames": frames,
    }, ensure_ascii=False))


try:
    asyncio.run(main())
except Exception as error:
    print(json.dumps({"ok": False, "bvid": bvid, "error": str(error)}, ensure_ascii=False))
    raise SystemExit(1)
