"""测试用传输：可编程返回。"""

from __future__ import annotations

from bridge.models import Message, OutboundReply
from bridge.transport.base import CareDecision, HealthStatus


class FakeTransport:
    """记录调用，按队列返回预设值。"""

    def __init__(self) -> None:
        self.delivered: list[Message] = []
        self.heartbeats: list[HealthStatus] = []
        self.replies: list[OutboundReply | None] = []
        self.permission: bool = True
        self.vision_text: str = "fake-vision"

    async def deliver(self, message: Message) -> OutboundReply | None:
        self.delivered.append(message)
        if self.replies:
            return self.replies.pop(0)
        return None

    async def heartbeat(self, status: HealthStatus) -> None:
        self.heartbeats.append(status)

    async def send_permission(self, chat_id: str) -> bool:
        return self.permission

    def care_due(self, last_ms: int = 0, sent_today: int = 0):
        return None

    def care_generate(self, chat_id: str) -> str:
        return ""

    def care_sent(
        self, chat_id: str, name: str, text: str, kind: str = "private"
    ) -> None:
        return None

    async def vision(self, image: bytes, mime: str = "image/jpeg") -> str:
        return self.vision_text

    async def contacts_sync(self, contacts: list) -> None:
        return None
