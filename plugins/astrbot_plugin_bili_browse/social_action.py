#!/usr/bin/env python3
"""B站写动作：点赞、关注 UP、发评论/回复。

用法：
    python social_action.py <bili-duty-home> like <bvid>
    python social_action.py <bili-duty-home> follow <bvid>
    python social_action.py <bili-duty-home> comment <bvid> <text> [rpid] [root]

脚本只负责真的调用 B站；是否允许、次数与目标限制由 AstrBot 插件决定。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

# bili_reply 也过 MCP 的白名单闸；本脚本显式打开它。
os.environ["BILI_MCP_TOOLS"] = "bili_reply"


def _out(value: dict) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.stdout.write(json.dumps(value, ensure_ascii=False) + "\n")


async def _main(home: Path, action: str, args: list[str]) -> dict:
    sys.path.insert(0, str(home))
    import mcp_server  # noqa: PLC0415
    from bilibili_api import session, user, video  # noqa: PLC0415

    cred = mcp_server.load_credential()
    if not cred:
        return {"ok": False, "error": "B站没有登录凭据。"}
    try:
        me = await session.get_self_info(credential=cred)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"B站登录已失效（{exc}），不能执行写动作。"}
    if not isinstance(me, dict) or not (me.get("mid") or me.get("uid")):
        return {"ok": False, "error": "B站登录已失效，不能执行写动作。"}
    if not args:
        return {"ok": False, "error": "缺少目标 BV 号。"}
    bvid = str(args[0]).strip()

    if action == "like":
        v = video.Video(bvid=bvid, credential=cred)
        try:
            already = await v.has_liked()
        except Exception:  # noqa: BLE001
            already = False
        if already:
            return {"ok": True, "action": "like", "bvid": bvid, "already": True, "message": "这条已经点过赞了。"}
        res = await v.like(True)
        return {"ok": True, "action": "like", "bvid": bvid, "already": False, "result": str(res)[:300], "message": "已点赞。"}

    if action == "follow":
        try:
            info = await video.Video(bvid=bvid, credential=cred).get_info()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"取 UP 主信息失败：{exc}"[:300]}
        owner = info.get("owner") or {}
        mid = owner.get("mid")
        name = owner.get("name") or ""
        if not mid:
            return {"ok": False, "error": "这条视频没有 UP 主 mid。"}
        u = user.User(uid=int(mid), credential=cred)
        try:
            relation = await u.get_relation()
        except Exception:  # noqa: BLE001
            relation = {}
        # B站 relation.attribute: 0 未关注，2 已关注，6 互关；不同版本返回形状略有差异。
        attr = None
        if isinstance(relation, dict):
            rel = relation.get("relation")
            if isinstance(rel, dict):
                attr = rel.get("attribute")
        if attr in (2, 6):
            return {"ok": True, "action": "follow", "bvid": bvid, "uid": mid, "name": name, "already": True, "message": "已经关注过这个 UP 了。"}
        res = await u.modify_relation(relation=user.RelationType.SUBSCRIBE)
        return {"ok": True, "action": "follow", "bvid": bvid, "uid": mid, "name": name, "already": False, "result": str(res)[:300], "message": f"已关注 UP：{name or mid}。"}

    if action == "comment":
        if len(args) < 2 or not str(args[1]).strip():
            return {"ok": False, "error": "评论内容不能为空。"}
        text = str(args[1])
        try:
            rpid = int(args[2]) if len(args) > 2 and str(args[2]).strip() else 0
        except ValueError:
            rpid = 0
        try:
            root = int(args[3]) if len(args) > 3 and str(args[3]).strip() else 0
        except ValueError:
            root = 0
        raw = await mcp_server.bili_reply(bvid=bvid, text=text, rpid=rpid, root=root)
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            data = {"ok": False, "error": str(raw)[:300]}
        if isinstance(data, dict):
            data.setdefault("action", "comment")
            data.setdefault("bvid", bvid)
            if data.get("success") and "ok" not in data:
                data["ok"] = True
        return data if isinstance(data, dict) else {"ok": False, "error": "评论接口返回异常"}

    return {"ok": False, "error": f"未知动作：{action}"}


def main() -> None:
    if len(sys.argv) < 3:
        _out({"ok": False, "error": "参数不足"})
        return
    try:
        result = asyncio.run(_main(Path(sys.argv[1]).resolve(), str(sys.argv[2]), sys.argv[3:]))
        _out(result)
    except Exception as exc:  # noqa: BLE001
        _out({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400]})


if __name__ == "__main__":
    main()
