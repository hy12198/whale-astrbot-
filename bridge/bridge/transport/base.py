"""RelayTransport 接口。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from bridge.models import Message, OutboundReply


@dataclass(frozen=True, slots=True)
class HealthStatus:
    account: str
    listener: bool
    inbox_lag_s: float
    outbox_pending: int


@dataclass(frozen=True, slots=True)
class CareDecision:
    chat_id: str
    name: str = ""
    kind: str = "private"


class RelayTransport(Protocol):
    """与 relay 的全部交互。"""

    async def deliver(self, message: Message) -> OutboundReply | None:
        """把一条收到的消息交给 relay，拿回要发的内容。"""

    async def heartbeat(self, status: HealthStatus) -> None: ...

    async def send_permission(self, chat_id: str) -> bool: ...

    def care_due(self, last_ms: int, sent_today: int) -> CareDecision | None: ...

    def care_generate(self, chat_id: str) -> str: ...

    def care_sent(
        self, chat_id: str, name: str, text: str, kind: str = "private"
    ) -> None: ...

    async def vision(self, image: bytes, mime: str = "image/jpeg") -> str: ...

    async def contacts_sync(self, contacts: list) -> None: ...
