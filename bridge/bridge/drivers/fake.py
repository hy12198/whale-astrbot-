"""测试用驱动：内存实现，不碰 UIA。"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from bridge.drivers.base import Account, AttachmentKind, Contact
from bridge.models import Chat, Message, SendResult


class FakeDriver:
    """可编排的假驱动：预置会话/消息，断言发送行为。"""

    def __init__(self, account: Account) -> None:
        self._account = account
        self._chats: dict[str, Chat] = {}
        self._messages: dict[str, list[Message]] = defaultdict(list)
        self.sent: list[tuple[str, str]] = []
        self.attachments: list[tuple[str, str]] = []
        self.focused: list[str] = []
        self._fail_send: set[str] = set()

    # ---- 编排 ----
    def add_chat(self, chat: Chat) -> None:
        self._chats[chat.id] = chat

    def add_message(self, msg: Message) -> None:
        self._messages[msg.chat_id].append(msg)

    def fail_next_send(self, chat_id: str) -> None:
        self._fail_send.add(chat_id)

    # ---- WeChatDriver ----
    def account(self) -> Account:
        return self._account

    def window_alive(self) -> bool:
        return True

    def ensure_foreground(self) -> None:
        self.focused.append("foreground")

    def sessions(self, limit: int = 500) -> list[Chat]:
        return list(self._chats.values())[:limit]

    def messages(self, chat_id: str, limit: int = 20) -> list[Message]:
        return self._messages.get(chat_id, [])[-limit:]

    def new_messages(self, chat_id: str, since_seq: int) -> list[Message]:
        return [m for m in self._messages.get(chat_id, []) if m.seq > since_seq]

    def contacts(self) -> list[Contact]:
        return [Contact(id=c.id, name=c.name, is_group=c.is_group) for c in self._chats.values()]

    def send_text(self, chat_id: str, text: str, *, quote: str | None = None) -> SendResult:
        if chat_id in self._fail_send:
            self._fail_send.discard(chat_id)
            return SendResult(ok=False, state="failed", reason="fake_failure")
        self.sent.append((chat_id, text))
        return SendResult(ok=True, state="confirmed")

    def send_attachment(
        self, chat_id: str, path: Path, kind: AttachmentKind
    ) -> SendResult:
        self.attachments.append((chat_id, str(path)))
        return SendResult(ok=True, state="confirmed")

    def read_composer(self, chat_id: str) -> str:
        return ""

    def clear_composer(self, chat_id: str) -> None:
        return None

    def download_image(self, message: Message) -> bytes | None:
        return b"fake-image"

    def download_voice(self, message: Message) -> bytes | None:
        return b"fake-voice"
