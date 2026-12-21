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
# 2026-12-22：没官方字幕时接本地 ASR（bili_transcribe_start），白名单一起开
_NEED_TOOLS = [
    "bili_video_info",
    "bili_subtitle",
    "bili_comments",
    "bili_frames",
    "bili_transcribe_start",
    "bili_transcribe_result",
]
_current = [t.strip() for t in os.environ.get("BILI_MCP_TOOLS", "").split(",") if t.strip()]
os.environ["BILI_MCP_TOOLS"] = ",".join(dict.fromkeys(_current + _NEED_TOOLS))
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


def _tmp_dir() -> Path:
    return Path(mcp_server.DUTY_HOME) / "tmp"


async def transcript_of(target):
    """没有官方字幕时的兜底：复用旧家的本地 ASR（2026-12-22）。

    ① tmp/<bv>.txt 已存在 ⇒ 直接用（跨轮/跨进程复用，不重跑）；
    ② 否则起一条后台转写（bili_transcribe_start 立刻返回 job_id，
       子进程 DETACHED，本进程退出后继续跑），下一轮再读就能拿到文字。
    """
    out = _tmp_dir() / (target + ".txt")
    try:
        if out.exists():
            text = out.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                return {"ok": True, "state": "done", "source": "local_asr", "text": text[:12000]}
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "error": str(error)[:200]}
    try:
        raw = await mcp_server.bili_transcribe_start(target)
        data = parse(raw, {"raw": str(raw)})
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "error": str(error)[:200]}
    if isinstance(data, dict) and data.get("state") == "done" and data.get("text"):
        return {"ok": True, "state": "done", "source": "local_asr", "text": str(data["text"])[:12000]}
    if isinstance(data, dict) and data.get("ok") is False:
        return {"ok": False, "error": str(data.get("error") or "启动转写失败")[:200]}
    # 等子进程把 pid 写进 .running 再退出：避免 asyncio.run 收尾把刚起的任务取消掉
    running = _tmp_dir() / (target + ".running")
    for _ in range(20):
        if running.exists():
            break
        await asyncio.sleep(0.1)
    return {
        "ok": True,
        "state": "running",
        "job_id": str((data.get("job_id") if isinstance(data, dict) else "") or ""),
    }


async def main():
    info = await mcp_server.bili_video_info(bvid)
    subtitle = await mcp_server.bili_subtitle(bvid)
    sub = parse(subtitle, {"text": subtitle})
    transcript = {}
    if not str((sub or {}).get("text") or "").strip():
        transcript = await transcript_of(bvid)
    comments = await mcp_server.bili_comments(bvid, 8)
    frames = await frames_of(bvid)
    print(json.dumps({
        "ok": True,
        "bvid": bvid,
        "info": parse(info, {"raw": info}),
        "subtitle": sub,
        "transcript": transcript,
        "comments": parse(comments, {"comments": []}),
        "frames": frames,
    }, ensure_ascii=False))


def run():
    try:
        asyncio.run(main())
    except Exception as error:
        print(json.dumps({"ok": False, "bvid": bvid, "error": str(error)}, ensure_ascii=False))
        raise SystemExit(1)


if __name__ == "__main__":
    run()
