"""灰度门：shadow / partial / full。

Shadow：只读（不调 relay 的 deliver，只记录比对的「将要说的话」）
Partial：按 chat_id 哈希决定是否接管
Full：全量接管
"""

from __future__ import annotations

import hashlib

from bridge.config import RolloutConfig


def should_handle(config: RolloutConfig, chat_id: str) -> bool:
    mode = (config.mode or "shadow").lower()
    if mode == "full":
        return True
    if mode == "shadow":
        return False
    if mode == "partial":
        digest = hashlib.sha256(chat_id.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") / 0xFFFFFFFF
        return bucket < max(0.0, min(1.0, config.partial_ratio))
    return False
