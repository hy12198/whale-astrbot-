"""只读库封装：把 wechatauto 返回的 dict 转成类型安全的 Message/Chat。

不在模块顶层 import wechatauto——M0 的「零 UIA 依赖」要保持，
真实现由 main.py 注入。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from bridge.drivers.base import Contact
from bridge.models import Chat, Message, MessageKind

log = logging.getLogger("bridge.database.reader")

_KIND_MAP = {
    "文本": MessageKind.TEXT,
    "图片": MessageKind.IMAGE,
    "表情": MessageKind.EMOJI,
    "动画表情": MessageKind.EMOJI,
    "语音": MessageKind.VOICE,
    "文件": MessageKind.FILE,
}

# 微信 4.x 把长文本存成 zstd 帧（帧头 28b52ffd）；解释器缺 zstandard 时
# vendor 解不开，content 回落成占位符 "[文本]"。
# 这东西**绝不能当正文发出去**——对方看到的是「她在答非所问」，而不是「她没读懂」。
_PLACEHOLDER = re.compile(
    r"^\[(文本|图片|语音|视频|文件|动画表情|表情|链接|名片|笔记|聊天记录|位置|音乐)\]$"
)
DEGRADED_TEXT = (
    "（主人发了一条消息，但桥接没读到内容：微信 4.x 的长文本是压缩帧，当前环境解不开。）"
    "按「他刚说了句话但我没看清」回应，并请对方重发、或者拆成短一点的几段；不要假装知道内容。"
)


def _kind(raw: str) -> MessageKind:
    return _KIND_MAP.get(str(raw or ""), MessageKind.CARD)


def _recover_bytes(raw: dict[str, Any]) -> str:
    """vendor 若把原始字节留在 dict 里，就在这里自己再解一次。

    现在 vendor 的 `_friendly_content` 只回传字符串，所以这条路通常是空的；
    留着是因为它一旦可用，就能把 30% 的丢消息直接救回来，比降级强。
    """
    for key in ("compress_content", "content_bytes", "raw_content"):
        blob = raw.get(key)
        if not isinstance(blob, (bytes, bytearray)) or not blob:
            continue
        data = bytes(blob)
        if data[:4] == b"\x28\xb5\x2f\xfd":
            for mod in ("zstandard", "zstd"):
                try:
                    z = __import__(mod)
                    text = z.ZstdDecompressor().decompress(data).decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    continue
                if text.strip():
                    return text.strip()
        try:
            text = data.decode("utf-8").strip()
        except UnicodeDecodeError:
            continue
        if text:
            return text
    return ""


def to_message(raw: dict[str, Any], chat_id: str) -> Message:
    """把一条库记录转成不可变 Message。

    正文是占位符时：先尝试从 dict 里的原始字节救回来；救不回来就明确降级
    （`raw["degraded"]=True` + 一句人话），**绝不允许**把 "[文本]" 或空串塞给模型。
    """
    kind = _kind(raw.get("type") or "")
    text = str(raw.get("content") or "")
    out = dict(raw)
    stripped = text.strip()

    if _PLACEHOLDER.match(stripped):
        recovered = _recover_bytes(raw)
        if recovered:
            text = recovered
            out["recovered"] = True
            log.info(
                "content_recovered chat=%s id=%s type=%s len=%s",
                chat_id,
                out.get("local_id") or out.get("id"),
                raw.get("type"),
                len(recovered),
            )
        else:
            out["degraded"] = True
            blob = raw.get("compress_content")
            log.warning(
                "content_placeholder chat=%s id=%s type=%s placeholder=%s "
                "content_len=%s raw_len=%s head=%s",
                chat_id,
                out.get("local_id") or out.get("id"),
                raw.get("type"),
                stripped,
                len(text),
                len(blob) if isinstance(blob, (bytes, bytearray)) else "-",
                bytes(blob[:4]).hex() if isinstance(blob, (bytes, bytearray)) else "-",
            )
            # 文本类：换成一句人话；媒体类交给 media/voice 服务，别编一段文字
            text = DEGRADED_TEXT if kind is MessageKind.TEXT else ""
    elif kind is MessageKind.TEXT and not stripped:
        out["degraded"] = True
        log.warning(
            "content_empty chat=%s id=%s type=%s",
            chat_id,
            out.get("local_id") or out.get("id"),
            raw.get("type"),
        )
        text = DEGRADED_TEXT

    return Message(
        id=str(raw.get("local_id") or raw.get("id") or ""),
        chat_id=chat_id,
        sender_id=str(raw.get("sender_username") or raw.get("sender") or ""),
        kind=kind,
        text=text,
        created_at=float(raw.get("create_time") or 0.0),
        seq=int(raw.get("sort_seq") or 0),
        raw=out,
    )


class WeChatDBReader:
    """包一层 wechatauto 的 WeChatDB，只暴露只读方法。"""

    def __init__(self, db: Any) -> None:
        self._db = db

    def sessions(self, limit: int = 500) -> list[Chat]:
        """会话列表。

        注意：vendor 的 `get_sessions()` **不返回昵称**（只有 username/summary），
        以前这里 `s.get("nickname")` 永远是空 → Chat.name 退化成 wxid 原文 →
        发送时 `open_chat(wxid)` 把 wxid 打进搜索框（微信搜索框不认 wxid）。
        现在缺昵称就问一次 `get_nickname()`。
        """
        out: list[Chat] = []
        for s in self._db.get_sessions(limit=limit) or []:
            username = str(s.get("username") or "")
            name = str(s.get("nickname") or "").strip()
            if not name:
                name = self._nickname(username)
            out.append(
                Chat(
                    id=username,
                    name=name or username,
                    is_group=username.endswith("@chatroom"),
                )
            )
        return out

    def _nickname(self, username: str) -> str:
        if not username:
            return ""
        try:
            return str(self._db.get_nickname(username) or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def messages(self, chat_id: str, limit: int = 20) -> list[Message]:
        rows = self._db.get_messages(chat_id, limit=limit) or []
        return [to_message(r, chat_id) for r in rows]

    def new_messages(self, chat_id: str, since_seq: int) -> list[Message]:
        rows = self._db.get_new_messages(chat_id, since_seq=since_seq) or []
        return [to_message(r, chat_id) for r in rows]

    def contacts(self) -> list[Contact]:
        out: list[Contact] = []
        for c in self._db.get_contacts() or []:
            out.append(
                Contact(
                    id=str(c.get("username") or ""),
                    name=str(c.get("nickname") or c.get("username") or ""),
                    is_group=str(c.get("username") or "").endswith("@chatroom"),
                )
            )
        return out
