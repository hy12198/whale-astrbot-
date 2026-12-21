"""不可变数据模型。

消息一旦进入系统就不能被改写——旧桥接最臭的毛病就是各层随手改 dict。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable


class MessageKind(StrEnum):
    TEXT = "text"
    IMAGE = "image"
    EMOJI = "emoji"
    VOICE = "voice"
    FILE = "file"
    CARD = "card"
    SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class Chat:
    id: str
    name: str
    is_group: bool = False
    last_message_at: float | None = None


@dataclass(frozen=True, slots=True)
class Message:
    id: str
    chat_id: str
    sender_id: str
    kind: MessageKind
    text: str
    created_at: float
    seq: int
    raw: dict = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class SendResult:
    ok: bool
    state: str
    reason: str = ""
    detail: str = ""


@dataclass(frozen=True, slots=True)
class OutboundReply:
    chat_id: str
    bubbles: tuple[str, ...]
    sticker_id: str | None = None
    quote: str | None = None
    # C-3：提醒发送需要拿到「真正发完/失败」的结果才能回执给 relay。
    # 普通回复不设，保持 None，不影响既有装配。
    on_result: Callable[[bool, str], None] | None = field(
        default=None, compare=False, repr=False
    )
