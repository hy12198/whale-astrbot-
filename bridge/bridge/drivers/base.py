"""WeChatDriver 接口 + 驱动层数据模型。

所有「微信能做的事」都必须在这里有方法。未来换协议直连，只实现这个接口。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from bridge.models import Chat, Message, SendResult


@dataclass(frozen=True, slots=True)
class Account:
    wxid: str
    name: str
    window_handle: int = 0


@dataclass(frozen=True, slots=True)
class Contact:
    id: str
    name: str
    is_group: bool = False


class AttachmentKind(StrEnum):
    IMAGE = "image"
    STICKER = "sticker"
    FILE = "file"
    VIDEO = "video"


class WeChatDriver(Protocol):
    """与微信交互的唯一入口。"""

    # ---- 账号 / 窗口 ----
    def account(self) -> Account: ...

    def window_alive(self) -> bool: ...

    def ensure_foreground(self) -> None:
        """把微信拉到前台（仅表情包等必须的场景调用）。"""

    # ---- 读 ----
    def sessions(self, limit: int = 500) -> list[Chat]: ...

    def messages(self, chat_id: str, limit: int = 20) -> list[Message]: ...

    def new_messages(self, chat_id: str, since_seq: int) -> list[Message]: ...

    def contacts(self) -> list[Contact]: ...

    # ---- 发 ----
    def send_text(
        self, chat_id: str, text: str, *, quote: str | None = None
    ) -> SendResult: ...

    def send_attachment(
        self, chat_id: str, path: Path, kind: AttachmentKind
    ) -> SendResult: ...

    def read_composer(self, chat_id: str) -> str: ...

    def clear_composer(self, chat_id: str) -> None: ...

    # ---- 媒体 ----
    def download_image(self, message: Message) -> bytes | None: ...

    def download_voice(self, message: Message) -> bytes | None: ...
