"""媒体服务：图片 → 文本描述。

依赖注入：解密函数来自 driver（vendor MediaDownloader 封装），
vision 来自 transport。本模块不 import 任何 UIA。
"""

from __future__ import annotations

import logging
import time
from typing import Callable

from bridge.models import Message

log = logging.getLogger("bridge.media")


class MediaService:
    def __init__(
        self,
        decrypt: Callable[[Message], bytes | None],
        vision: Callable[[bytes], str],
        retries: int = 8,
        retry_delay_s: float = 0.25,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._decrypt = decrypt
        self._vision = vision
        self._retries = max(1, int(retries))
        self._retry_delay_s = max(0.0, float(retry_delay_s))
        self._sleep = sleep or time.sleep

    def describe(self, message: Message) -> str:
        """返回图片描述；取不到图或识别失败返回空串（调用方按无描述处理）。

        C-13（2026-12-18）：微信刚把图片消息写进库时，本地 .dat/_t.dat 副本
        和 packed_info 可能还差一两秒才就绪。以前只读一次，读空就报“没识别
        出来”；现在短暂等待/重试几次（默认最多 ~1.75 秒），仍失败才返回空。
        """
        data: bytes | None = None
        for attempt in range(1, self._retries + 1):
            try:
                data = self._decrypt(message)
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "decrypt failed (attempt %d/%d): %r",
                    attempt,
                    self._retries,
                    exc,
                )
                data = None
            if data:
                break
            if attempt < self._retries:
                self._sleep(self._retry_delay_s)
        if not data:
            log.warning(
                "image unavailable after %d tries (message=%s)",
                self._retries,
                getattr(message, "id", ""),
            )
            return ""
        try:
            return self._vision(data) or ""
        except Exception as exc:  # noqa: BLE001
            log.warning("vision failed: %r", exc)
            return ""
