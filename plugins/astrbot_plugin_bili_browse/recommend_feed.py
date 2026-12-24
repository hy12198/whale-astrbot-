#!/usr/bin/env python3
"""取当前登录账号的 B站首页推荐流（不是匿名首页抓取）。

用法：
    python recommend_feed.py <bili-duty-home> [num] [pages]

输出一行 JSON。需要 bili-duty 家目录里的 bili_credential.json。
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
from pathlib import Path


def _out(value: dict) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.stdout.write(json.dumps(value, ensure_ascii=False) + "\n")


def _item_to_video(it: dict) -> dict | None:
    if not isinstance(it, dict):
        return None
    goto = str(it.get("goto") or "av")
    if goto not in ("av", "video"):
        return None
    bvid = str(it.get("bvid") or "").strip()
    if not bvid:
        return None
    owner = it.get("owner") if isinstance(it.get("owner"), dict) else {}
    stat = it.get("stat") if isinstance(it.get("stat"), dict) else {}
    dur = it.get("duration")
    if isinstance(dur, (int, float)):
        duration = f"{int(dur) // 60}:{int(dur) % 60:02d}"
    else:
        duration = str(dur or "")
    reason = ""
    rcmd = it.get("rcmd_reason")
    if isinstance(rcmd, dict):
        reason = str(rcmd.get("content") or "")
    elif isinstance(rcmd, str):
        reason = rcmd
    return {
        "bvid": bvid,
        "title": str(it.get("title") or "").strip(),
        "author": str(owner.get("name") or ""),
        "author_mid": owner.get("mid"),
        "play": stat.get("view", 0),
        "danmaku": stat.get("danmaku", 0),
        "like": stat.get("like", 0),
        "duration": duration,
        "pubdate": it.get("pubdate", 0),
        "reason": reason[:120],
        "cover": str(it.get("pic") or ""),
    }


async def _fetch(home: Path, num: int, pages: int) -> dict:
    sys.path.insert(0, str(home))
    import mcp_server  # noqa: PLC0415
    from bilibili_api import homepage, session  # noqa: PLC0415

    cred = mcp_server.load_credential()
    if not cred:
        return {"ok": False, "error": "B站没有登录凭据；先用 bili-duty 的登录流程扫码。"}
    try:
        me = await session.get_self_info(credential=cred)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "loggedIn": False,
            "error": f"B站登录已失效（{exc}），需要重新扫码登录；不能把匿名推荐当作你的账号推荐。",
        }
    if not isinstance(me, dict) or not (me.get("mid") or me.get("uid")):
        return {
            "ok": False,
            "loggedIn": False,
            "error": "B站登录已失效，需要重新扫码登录；不能把匿名推荐当作你的账号推荐。",
        }
    videos: list[dict] = []
    seen: set[str] = set()
    for page in range(pages):
        try:
            await asyncio.sleep(random.uniform(0.6, 1.6))
            data = await homepage.get_videos(credential=cred)
        except Exception as exc:  # noqa: BLE001
            if not videos:
                return {"ok": False, "error": f"取推荐流失败：{exc}"[:300]}
            break
        items = []
        if isinstance(data, dict):
            items = data.get("item") or data.get("data") or []
        elif isinstance(data, list):
            items = data
        for it in items:
            video = _item_to_video(it)
            if not video or video["bvid"] in seen:
                continue
            seen.add(video["bvid"])
            videos.append(video)
            if len(videos) >= num:
                break
        if len(videos) >= num:
            break
    return {
        "ok": True,
        "loggedIn": True,
        "source": "homepage_recommend",
        "count": len(videos),
        "pages": pages,
        "videos": videos[:num],
    }


def main() -> None:
    if len(sys.argv) < 2:
        _out({"ok": False, "error": "需要 bili-duty 家目录参数"})
        return
    try:
        home = Path(sys.argv[1]).resolve()
        num = max(1, min(int(sys.argv[2]) if len(sys.argv) > 2 else 30, 60))
        pages = max(1, min(int(sys.argv[3]) if len(sys.argv) > 3 else 2, 3))
        _out(asyncio.run(_fetch(home, num, pages)))
    except Exception as exc:  # noqa: BLE001
        _out({"ok": False, "error": f"取推荐流脚本异常：{exc}"[:300]})


if __name__ == "__main__":
    main()
