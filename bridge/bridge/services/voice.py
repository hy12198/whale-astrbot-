"""语音服务：语音 → 文本（ASR 在 relay 侧）。"""

from __future__ import annotations

import logging
from typing import Callable

from bridge.models import Message

log = logging.getLogger("bridge.voice")


class VoiceService:
    def __init__(
        self,
        download: Callable[[Message], bytes | None],
        transcribe: Callable[[bytes], str],
    ) -> None:
        self._download = download
        self._transcribe = transcribe

    def transcribe(self, message: Message) -> str:
        try:
            data = self._download(message)
        except Exception as exc:  # noqa: BLE001
            log.warning("voice download failed: %r", exc)
            return ""
        if not data:
            return ""
        try:
            return self._transcribe(data) or ""
        except Exception as exc:  # noqa: BLE001
            log.warning("voice transcribe failed: %r", exc)
            return ""
